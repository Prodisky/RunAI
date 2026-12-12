import base64
import json
import os
import re
import subprocess
import time
import traceback
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from ollama import Client
from openai import OpenAI

from opencc import OpenCC

# =========================
# OpenCC
# =========================

# 在模組層級初始化轉換器，避免每次呼叫函數時重複載入字典檔（大幅提升效能）
# s2twp：簡體中文 -> 台灣繁體中文（含台灣慣用詞彙轉換，如「视频」→「影片」、「软件」→「軟體」）
_cc = OpenCC("s2twp")

# 程式碼區塊（含未閉合）與行內程式碼：原樣保留
_CODE = r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|`[^`\n]+`"

def Convert2TW(text: str,
                  replacements: dict[str, str] = {"質量": "品質", "魯棒性": "穩健性", "臺": "台"},
                  keep: tuple[str, ...] = ("法律程序", "程序正義", "對象", "類型")) -> str:
    """
    replacements: OpenCC 沒收錄的詞，轉換「之後」套用，key 寫繁體。
    keep: 不可被改動的詞，例如 ("法律程序", "程序正義")，需與原文字形一致。
    """
    Wrap = re.fullmatch(r"\s*(```(?:markdown|md|text)[ \t]*\n)(.*?)(\n```)\s*", text or "", re.S)
    if Wrap:
        return Wrap[1] + Convert2TW(Wrap[2], replacements, keep) + Wrap[3]

    protected = "|".join([_CODE] + [re.escape(w) for w in sorted(keep, key=len, reverse=True)])
    parts = re.split(f"({protected})", text or "", flags=re.S)

    for i in range(0, len(parts), 2):
        seg = _cc.convert(parts[i])
        for src, dst in (replacements or {}).items():
            seg = seg.replace(src, dst)
        parts[i] = seg

    return "".join(parts)


# =========================
# 設定
# =========================

FromPaths = ["Datas", "RunAI"]

DefaultHosts = {
    "Ollama": "http://localhost:11434",
    "LMStudio": "http://localhost:1234",
}

# 檔案最後修改時間距今不足此秒數時，視為可能還在複製中，先等待
SettleSeconds = 2.0
# 沒有可處理檔案但有「太新」的檔案時，每隔幾秒重新掃描
PollSeconds = 1.0


# =========================
# 基本工具
# =========================

def Paths(Pathnames=()):
    ReturnPath = ""
    for Name in Pathnames:
        ReturnPath = os.path.join(ReturnPath, Name)
    return ReturnPath


def OpenTXT(Filename):
    with open(Filename, "r", encoding="utf-8") as file:
        return file.read()


def OpenJSON(Filename):
    with open(Filename, "r", encoding="utf-8") as jsonFile:
        return json.load(jsonFile, object_pairs_hook=OrderedDict)


def SaveTXT(Filename, Content):
    if Filename == "" or Content == "":
        return
    with open(Filename, "w", encoding="utf-8") as file:
        file.write(Content)


def SaveTXTinDir(Dir, Filename, Content):
    if Filename == "" or Content == "":
        return
    if Dir != "":
        os.makedirs(Dir, exist_ok=True)
        Filename = os.path.join(Dir, Filename)
    SaveTXT(Filename, Content)


def SaveJSONinDir(Dir, Filename, Data):
    SaveTXTinDir(Dir, Filename, json.dumps(Data, ensure_ascii=False, indent=2))


def Rate(n, secs):
    return round(n / secs, 2) if secs > 0 else 0

# =========================
# 圖片
# =========================

def EncodeImageToBase64(image_path):
    try:
        Ext = Path(image_path).suffix.lower()
        MimeType = {
            ".png": "image/png",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }.get(Ext, "image/jpeg")

        with open(image_path, "rb") as image_file:
            Encoded = base64.b64encode(image_file.read()).decode("utf-8")
        return f"data:{MimeType};base64,{Encoded}"
    except Exception as e:
        print(f"❌ 圖片編碼失敗 ({image_path}): {e}")
        return None


def ResolveImages(Images):
    """轉成絕對路徑，不存在的圖片提示後略過"""
    Result = []
    for Img in Images or []:
        Full = os.path.abspath(Img)
        if Path(Full).is_file():
            Result.append(Full)
        else:
            print(f"⚠️ 找不到圖片，已略過: {Img}")
    return Result


# =========================
# 訊息組裝
# =========================

def BuildMessages(App, Role, SystemPrompt, Prompt, Images):
    Messages = []
    if SystemPrompt:
        Messages.append({"role": "system", "content": SystemPrompt})

    if App == "Ollama":
        Message = {"role": Role, "content": Prompt}
        if Images:
            Message["images"] = Images
        Messages.append(Message)
    else:
        ContentList = [{"type": "text", "text": Prompt}]
        for Img in Images:
            Base64Image = EncodeImageToBase64(Img)
            if Base64Image:
                ContentList.append({"type": "image_url", "image_url": {"url": Base64Image}})
        Messages.append({"role": Role, "content": ContentList})
    return Messages


# =========================
# 後端：各自只負責產生 (thinking, content)
# =========================

def StreamOllama(Host, Model, Messages, Options, Think, Stream, Timeout, MaxRetries):
    client = Client(host=Host, timeout=Timeout)
    response = client.chat(
        model=Model,
        messages=Messages,
        think=Think,
        stream=Stream,
        options=Options,
    )
    if Stream:
        try:
            for chunk in response:
                yield (chunk.message.thinking or "", chunk.message.content or "")
        finally:
            # 超時中斷時關閉連線，伺服器端才會停止生成
            getattr(response, "close", lambda: None)()
    else:
        yield (response.message.thinking or "", response.message.content or "")


def StreamLMStudio(Host, Model, Messages, Options, Think, Stream, Timeout, MaxRetries):
    BaseUrl = Host if Host.rstrip("/").endswith("/v1") else f"{Host.rstrip('/')}/v1"
    client = OpenAI(base_url=BaseUrl, api_key="lm-studio", timeout=Timeout, max_retries=MaxRetries)

    Params = {
        "model": Model,
        "messages": Messages,
        "stream": Stream,
        "temperature": Options.get("temperature", 0.85),
        "top_p": Options.get("top_p", 0.95),
        # 標準 SDK 沒有 think 參數，必須走 extra_body
        "extra_body": {"think": Think},
    }
    for Key in ("max_tokens", "frequency_penalty", "presence_penalty", "seed", "stop"):
        if Key in Options:
            Params[Key] = Options[Key]

    response = client.chat.completions.create(**Params)

    if Stream:
        try:
            for chunk in response:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                yield (getattr(delta, "reasoning_content", None) or "", getattr(delta, "content", None) or "")
        finally:
            getattr(response, "close", lambda: None)()
    else:
        msg = response.choices[0].message
        yield (getattr(msg, "reasoning_content", None) or "", msg.content or "")


Backends = {"Ollama": StreamOllama, "LMStudio": StreamLMStudio}


# =========================
# 共用：顯示、定時存檔、<think> 備援解析
# =========================

def Ask(App, Host, Model, Messages, OutputDir, ThinkFilename, FinalFilename,
        SaveInterval, Options, OpenCC2TW, Think, Stream, Timeout, MaxRetries, MaxRunTime=7200):
    LastSaveTime = time.time()
    StartTime = time.time()
    BeginTime = time.time()
    ThinkTime = time.time()
    TimedOut = False

    InThinking = False
    ThinkBuffer = []
    FinalBuffer = []

    if Options:
        print(f"   {Options}")
    print("=" * 60)

    Generator = Backends[App](Host, Model, Messages, Options, Think, Stream, Timeout, MaxRetries)

    for thinking, content in Generator:
        if BeginTime == StartTime:
            BeginTime = time.time()
            ThinkTime = BeginTime
        if thinking:
            if not InThinking:
                InThinking = True
                print("🧠 THINKING", Model)
                print("=" * 60)
            print(thinking, end="", flush=True)
            ThinkBuffer.append(thinking)

        if content:
            if InThinking:
                SaveTXTinDir(OutputDir, ThinkFilename, "".join(ThinkBuffer).strip())
                print("\n\n" + "=" * 60)
                print("🎉 FINAL", Model)
                print("=" * 60)
                InThinking = False
                ThinkTime = time.time()
            print(content, end="", flush=True)
            FinalBuffer.append(content)

        if time.time() - LastSaveTime >= SaveInterval:
            LastSaveTime = time.time()
            SaveTXTinDir(OutputDir, ThinkFilename, "".join(ThinkBuffer).strip())
            SaveTXTinDir(OutputDir, FinalFilename, "".join(FinalBuffer).strip())

        # 超過最長執行時間（MaxRunTime <= 0 表示不限制）：保留已產生的內容並跳出
        if MaxRunTime and MaxRunTime > 0 and time.time() - StartTime >= MaxRunTime:
            TimedOut = True
            print(f"\n⏰ 超過最長執行時間 {MaxRunTime:g} 秒，中止本輪，保留已產生的內容")
            Generator.close()
            break

    ThinkResult = "".join(ThinkBuffer).strip()
    FinalResult = "".join(FinalBuffer).strip()

    # 備援：部分模型把 <think>...</think> 直接放在 content 裡
    if not ThinkResult:
        Match = re.search(r"<think>(.*?)</think>", FinalResult, re.S)
        if Match:
            ThinkResult = Match.group(1).strip()
            FinalResult = (FinalResult[:Match.start()] + FinalResult[Match.end():]).strip()

    # 思考內容可做除錯參考，保持原始內容。
    SaveTXTinDir(OutputDir, ThinkFilename, ThinkResult)

    # 只在最終結果視需要做繁簡轉換，過程不轉換。
    if OpenCC2TW == True:
        # 存原始內容，方便比對或除錯。
        SaveTXTinDir(OutputDir, FinalFilename.replace(".md", "_o.md"), FinalResult)
        FinalResult = Convert2TW(FinalResult)

    SaveTXTinDir(OutputDir, FinalFilename, FinalResult)

    EndTime = time.time()
    PrefillSecs = BeginTime - StartTime
    ThinkSecs = ThinkTime - BeginTime
    FinalSecs = EndTime - ThinkTime
    Elapsed = EndTime - StartTime
    print("\n" + "=" * 60)
    print(f"⏱️ 耗時 {Elapsed:.1f} 秒")
    return ThinkResult, FinalResult, PrefillSecs, ThinkSecs, FinalSecs, Elapsed, TimedOut


# =========================
# Auto 檔案管理
# =========================

def GetNextAutoFile(AutoDir):
    """
    每次都重新掃描。回傳 (檔名或None, 是否還有等待中的檔案)。
    - 取排序後第一個「已穩定」的 .json（檔名如 01_xxx.json 可控制順序）
    - 太新的檔案（可能還在複製）先跳過
    """
    Names = sorted(
        f for f in os.listdir(AutoDir)
        if f.lower().endswith(".json") and Path(os.path.join(AutoDir, f)).is_file()
    )
    if not Names:
        return None, False

    Now = time.time()
    for Name in Names:
        try:
            Age = Now - os.path.getmtime(os.path.join(AutoDir, Name))
        except OSError:
            continue
        if Age >= SettleSeconds:
            return Name, True
    return None, True  # 有檔案，但都還太新


def MoveToFinish(AutoFilePath, FinishDir):
    os.makedirs(FinishDir, exist_ok=True)
    Name = os.path.basename(AutoFilePath)
    Target = os.path.join(FinishDir, Name)
    if Path(Target).exists():
        Stem, Ext = os.path.splitext(Name)
        Target = os.path.join(FinishDir, f"{Stem}_{datetime.now().strftime('%H%M%S%f')}{Ext}")
    os.replace(AutoFilePath, Target)
    return Target


def LoadAutoJSON(AutoFilePath, Retry=3, Wait=1.0):
    """檔案可能剛寫入，JSON 不完整時稍等再讀"""
    for i in range(Retry):
        try:
            return OpenJSON(AutoFilePath)
        except json.JSONDecodeError:
            if i == Retry - 1:
                raise
            time.sleep(Wait)


# =========================
# 設定驗證與 Prompt 組合
# =========================

def UnloadModel(App, Host, Model):
    """卸載模型：連同該模型的 KV cache 一起釋放，下一次請求會重新載入"""
    try:
        if App == "Ollama":
            # keep_alive=0 且不給 prompt，Ollama 會立刻卸載模型
            Client(host=Host).generate(model=Model, prompt="", keep_alive=0)
            print(f"🧹 已要求 Ollama 卸載 {Model}")
        else:
            # LM Studio 沒有 OpenAI 相容的卸載端點，改用官方 lms CLI
            Result = subprocess.run(["lms", "unload", Model],
                                    capture_output=True, text=True, timeout=120)
            if Result.returncode == 0:
                print(f"🧹 已要求 LM Studio 卸載 {Model}")
            else:
                print(f"⚠️ lms unload 失敗: {(Result.stderr or Result.stdout).strip()}")
    except FileNotFoundError:
        print("⚠️ 找不到 lms 指令，請確認 LM Studio CLI 已安裝並在 PATH 內")
    except Exception as e:
        print(f"⚠️ 卸載模型失敗 ({Model}): {e}")


def AddNonce(Messages):
    """在整段輸入的最前面加上隨機字串，使 prefix cache 無法命中"""
    Tag = f"[run-id: {uuid.uuid4().hex[:8]}]\n"
    First = Messages[0]
    if isinstance(First["content"], str):
        First["content"] = Tag + First["content"]
    else:  # LM Studio 多模態 content 陣列
        First["content"][0]["text"] = Tag + First["content"][0]["text"]
    return Messages


def NormalizeConfig(Config):
    """回傳 (整理後設定, 錯誤訊息或None)"""
    App = Config.get("App", "")
    if App not in Backends:
        return None, f"不支援的 App: {App!r}（可用: {', '.join(Backends)}）"

    Models = Config.get("Models", [])
    if isinstance(Models, str):
        Models = [Models]
    if not isinstance(Models, list) or len(Models) == 0:
        return None, "未設定 Models"

    try:
        Loop = int(Config.get("Loop", 1))
    except (TypeError, ValueError):
        return None, f"Loop 不是整數: {Config.get('Loop')!r}"
    if Loop < 1:
        return None, "Loop 小於一"

    # 單輪最長執行時間（秒），預設 2 小時；0 或 null 表示不限制
    try:
        MaxRunTime = float(Config.get("MaxRunTime", 7200) or 0)
    except (TypeError, ValueError):
        return None, f"MaxRunTime 不是數字: {Config.get('MaxRunTime')!r}"

    Images = Config.get("Images", [])
    if isinstance(Images, str):
        Images = [Images]

    return {
        "App": App,
        "Models": Models,
        "Loop": Loop,
        "Host": Config.get("Host", DefaultHosts[App]),
        "Role": Config.get("Role", "user"),
        "SystemPrompt": Config.get("SystemPrompt", ""),
        "BasePrompt": Config.get("BasePrompt", ""),
        "Values": Config.get("Values", {}),
        "ValueFiles": Config.get("ValueFiles", {}),
        "Images": Images,
        "Options": Config.get("Options", {}),
        "OpenCC2TW": Config.get("OpenCC2TW", False),
        "Think": Config.get("Think", True),
        "Stream": Config.get("Stream", True),
        "SaveInterval": Config.get("SaveInterval", 30),
        "Timeout": Config.get("Timeout", 600),
        "MaxRetries": Config.get("MaxRetries", 2),
        "MaxRunTime": MaxRunTime,
        # none / unload / nonce / both
        "ClearCache": str(Config.get("ClearCache", "none")).lower(),
    }, None


def BuildPrompt(Config, AutoDir, LastResult):
    Prompt = Config["BasePrompt"]

    for Key, File in Config["ValueFiles"].items():
        if not File:
            continue
        FilePath = os.path.join(AutoDir, File)
        if Path(FilePath).is_file():
            Prompt = Prompt.replace("{[(" + Key + ")]}", OpenTXT(FilePath))
        else:
            print(f"⚠️ 找不到 ValueFiles 檔案 ({Key}): {FilePath}")

    for Key, Value in Config["Values"].items():
        Prompt = Prompt.replace("{[(" + Key + ")]}", str(Value))

    # 最後才取代 LastResult，避免其內容含有 {[(Key)]} 時被二次取代
    return Prompt.replace("{[(LastResult)]}", LastResult)


# =========================
# 處理單一 Auto 檔案
# =========================

def ProcessAutoFile(AutoFilePath, AutoDir, RunOutputDir, RunCount):
    AutoFile = os.path.basename(AutoFilePath)
    Stem = Path(AutoFile).stem
    OutputDir = os.path.join(RunOutputDir, Stem)

    AutoRun = LoadAutoJSON(AutoFilePath)

    try:
        Cycles = int(AutoRun.get("Cycles", 1))
    except (TypeError, ValueError, AttributeError):
        print(f"❌ Cycles 不是整數: {AutoRun.get('Cycles')!r}，略過此檔")
        return RunCount
    if Cycles < 1:
        print("❌ Cycles 小於一，略過此檔")
        return RunCount

    Run = AutoRun.get("Run", [])
    if not Run:
        print("⚠️ Run 為空，略過")
        return RunCount

    for Cycle in range(Cycles):
        print(f"\n週期：{Cycle + 1}/{Cycles}")
        LastResult = ""
        for Index, RawConfig in enumerate(Run, start=1):
            Config, Error = NormalizeConfig(RawConfig)
            if Error:
                print(f"❌ Run[{Index}] {Error}，略過此步驟")
                continue

            App = Config["App"]
            print(f"🧠 Run[{Index}] 使用 {App} @ {Config['Host']}")

            Images = ResolveImages(Config["Images"])
            if Images:
                print(f"📸 已載入圖片數量: {len(Images)}")

            for Round in range(Config["Loop"]):
                RunCount += 1

                try:
                    Model = Config["Models"][Round % len(Config["Models"])]
                    print(f"\n▶️ 第 {RunCount} 次執行（Run[{Index}] 第 {Round + 1}/{Config['Loop']} 輪）模型: {Model}")

                    BeginTime = datetime.now().isoformat(timespec="seconds")

                    Prompt = BuildPrompt(Config, AutoDir, LastResult)
                    Messages = BuildMessages(App, Config["Role"], Config["SystemPrompt"], Prompt, Images)

                    ClearCache = Config["ClearCache"]
                    if ClearCache in ("unload", "both"):
                        UnloadModel(App, Config["Host"], Model)
                    if ClearCache in ("nonce", "both"):
                        Messages = AddNonce(Messages)

                    ThinkResult, FinalResult, PrefillSecs, ThinkSecs, FinalSecs, Elapsed, TimedOut = Ask(
                        App=App,
                        Host=Config["Host"],
                        Model=Model,
                        Messages=Messages,
                        OutputDir=OutputDir,
                        ThinkFilename=f"Think {RunCount:02d}.md",
                        FinalFilename=f"Final {RunCount:02d}.md",
                        SaveInterval=Config["SaveInterval"],
                        Options=Config["Options"],
                        OpenCC2TW=Config["OpenCC2TW"],
                        Think=Config["Think"],
                        Stream=Config["Stream"],
                        Timeout=Config["Timeout"],
                        MaxRetries=Config["MaxRetries"],
                        MaxRunTime=Config["MaxRunTime"],
                    )

                    SaveJSONinDir(OutputDir, f"Meta {RunCount:02d}.json", {
                        "BeginTime": BeginTime,
                        "EndTime": datetime.now().isoformat(timespec="seconds"),
                        "Source": AutoFile,
                        "RunIndex": Index,
                        "Round": Round + 1,
                        "PromptChars": len(Prompt),
                        "ThinkChars": len(ThinkResult),
                        "FinalChars": len(FinalResult),
                        "PrefillSeconds": round(PrefillSecs, 2),
                        "ThinkSeconds": round(ThinkSecs, 2),
                        "FinalSeconds": round(FinalSecs, 2),
                        "ElapsedSeconds": round(Elapsed, 2),
                        "ThinkPerSecond": Rate(len(ThinkResult), ThinkSecs),
                        "FinalPerSecond": Rate(len(FinalResult), FinalSecs),
                        "CharsPerSecond": Rate(len(ThinkResult) + len(FinalResult), Elapsed),
                        "App": App,
                        "Host": Config["Host"],
                        "Model": Model,
                        "OutputDir": OutputDir,
                        "ThinkFilename": f"Think {RunCount:02d}.md",
                        "FinalFilename": f"Final {RunCount:02d}.md",
                        "SaveInterval": Config["SaveInterval"],
                        "Options": Config["Options"],
                        "OpenCC2TW": Config["OpenCC2TW"],
                        "Think": Config["Think"],
                        "Stream": Config["Stream"],
                        "TimedOut": TimedOut,
                        "MaxRetries": Config["MaxRetries"],
                        "MaxRunTime": Config["MaxRunTime"],
                        "Images": Images,
                        "ClearCache": ClearCache,
                        "Messages": Messages,
                    })

                    LastResult = FinalResult
                except Exception as e:
                    print(f"❌ 第 {RunCount} 次執行失敗: {e}")
                    SaveTXTinDir(OutputDir, f"Error {RunCount:02d}.txt", traceback.format_exc())
                    LastResult = ""
    return RunCount


# =========================
# 主程式
# =========================

def Main():
    Pathname = Paths(FromPaths)
    AutoDir = os.path.join(Pathname, "Auto")
    FinishDir = os.path.join(Pathname, "Finish")
    OutputPath = os.path.join(Pathname, "Output")

    for Dir in (AutoDir, FinishDir, OutputPath):
        os.makedirs(Dir, exist_ok=True)

    DateString = datetime.now().strftime("%m-%d")
    RunOutputDir = os.path.join(OutputPath, DateString)
    n = 0
    while Path(RunOutputDir).is_dir():
        n += 1
        RunOutputDir = os.path.join(OutputPath, f"{DateString}_{n}")

    RunCount = 0
    while True:
        AutoFile, HasFiles = GetNextAutoFile(AutoDir)

        if AutoFile is None:
            if HasFiles:
                time.sleep(PollSeconds)  # 有檔案但還在寫入，稍後再掃
                continue
            print("📄 Auto 內已沒有檔案，結束執行")
            break

        AutoFilePath = os.path.join(AutoDir, AutoFile)
        print("\n" + "#" * 60)
        print(f"📄 發現自動執行檔案: {AutoFile}")

        try:
            RunCount = ProcessAutoFile(AutoFilePath, AutoDir, RunOutputDir, RunCount)
        except Exception as e:
            print(f"❌ 執行時發生錯誤 ({AutoFile}): {e}")
            SaveTXTinDir(
                os.path.join(RunOutputDir, Path(AutoFile).stem),
                "Error.txt",
                f"{datetime.now().isoformat(timespec='seconds')}\n{traceback.format_exc()}",
            )

        # 正常結束或一般錯誤才會走到這裡，Ctrl+C 不會
        try:
            Moved = MoveToFinish(AutoFilePath, FinishDir)
            print(f"✅ 已處理並移動至: {Moved}")
        except Exception as e:
            print(f"❌ 搬移失敗 ({AutoFile}): {e}")
            raise  # 搬不走會造成無限重跑，直接中止比較安全


if __name__ == "__main__":
    Main()
