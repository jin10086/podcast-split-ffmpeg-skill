---
name: podcast-split-ffmpeg
description: Use this skill when Codex needs to split a large podcast or audio file with ffmpeg so every output file stays under 200MB. Trigger this skill when the user provides a podcast file plus timeline markers or chapter timestamps and wants Codex to choose safe split points, cut at those timestamps, validate the output sizes, and iterate if any segment is still too large. Works for common audio containers such as m4a, mp3, mp4, aac, and other ffmpeg-readable files.
---

# Podcast Split Ffmpeg

按用户提供的时间轴候选点拆分大播客文件，并确保每段都低于 200MB。

优先无损拆分：先用 `ffprobe` 读取总时长、码率和文件大小，再根据平均字节速率从时间轴里挑选安全切点。默认在候选点附近用 `silencedetect` 吸附到真实停顿处，最后用 `ffmpeg -c copy` 输出并逐段校验文件大小。

## 快速流程

1. 读取输入文件信息。
2. 解析用户给出的时间轴候选点。
3. 根据 200MB 上限估算每段允许的最大时长。
4. 在候选点中选择不超过该阈值的切点；必要时拆成多段。
5. 如果用户要求断在停顿处，在候选点附近搜索静音并把切点吸附过去。
6. 运行脚本或直接用 `ffmpeg` 拆分。
7. 检查每个输出文件大小；若有超限，继续在该段内追加切点并重试。

## 操作规则

1. 先确认文件是否真的需要拆分。若源文件已低于阈值，不要无意义重切。
2. 把用户给出的时间轴视为“候选切点”，不要擅自切在完全随机的位置，除非用户允许。
3. 优先选择“接近但不超过”估算上限的候选点，这样段数更少。
4. 若第一段接近 200MB，给后续每段预留余量，避免容器开销导致越界。
5. 默认使用流复制：`-c copy`。只有时间戳异常、切口损坏、或用户明确要求时才重编码。
6. 输出后必须逐段校验真实文件大小，不要只依赖估算。
7. 默认启用静音吸附，在时间轴附近搜静音点而不是死切。只有用户明确要求严格按时间码切时，才关闭这个行为。

## 选择切点

按下面顺序做：

1. 用 `ffprobe` 读取总时长和码率，或直接读取文件大小。
2. 用 `max_bytes / total_size * total_duration` 估算单段最大安全时长。
3. 在用户时间轴中找到不晚于该时长的候选点，作为第一刀。
4. 对剩余时长重复同样过程，直到最后一段也低于阈值。
5. 如果某段估算仍偏大，优先在该段内部选择更早的候选点。

示例：

- 文件 243MB，总时长约 4 小时 10 分。
- 200MB 阈值对应的安全比例大约是 `200 / 243`。
- 第一刀目标时长大约是总时长的 82% 左右。
- 若时间轴里有 `03:20:00`、`03:30:00`、`03:40:00`，优先选 `03:20:00` 或 `03:30:00`，不要选更晚的点。

## 使用脚本

先看规划，不直接写文件：

```bash
python3 scripts/split_podcast_by_markers.py INPUT_FILE \
  --markers 01:20:00 02:45:00 03:30:00 \
  --plan-only
```

确认方案后执行拆分：

```bash
python3 scripts/split_podcast_by_markers.py INPUT_FILE \
  --markers 03:25:07 \
  --output-dir OUTPUT_DIR
```

如果时间轴在文本里：

```bash
python3 scripts/split_podcast_by_markers.py INPUT_FILE \
  --markers-file timeline.txt \
  --output-dir OUTPUT_DIR
```

## 参数约定

- `--markers`: 直接给出多个切点，支持 `HH:MM:SS`、`MM:SS`、`SS`。
- `--markers-file`: 从文本文件读取切点；空行和 `#` 注释行会忽略。
- `--max-mb`: 每段最大体积，默认 `200`。
- `--plan-only`: 只输出估算方案，不执行 `ffmpeg`。
- `--force-reencode`: 当流复制失败或切口异常时，改用 AAC 128k 重编码。
- 默认会在每个候选切点前后搜索静音，并把切点移动到最近的静音中心。
- `--no-snap-to-silence`: 关闭静音吸附，严格按传入时间轴切。
- `--silence-window`: 搜索窗口，默认前后各 `30` 秒。
- `--silence-noise-db`: 静音阈值，默认 `-35dB`。
- `--silence-duration`: 最短静音时长，默认 `0.35` 秒。

## 输出要求

执行完成后要向用户明确给出：

1. 实际采用了哪些切点。
2. 每段对应的时间范围。
3. 每段输出文件路径和文件大小。
4. 是否全部低于 200MB。
5. 如果仍有超限，建议在哪个时间轴继续细分。

## 资源

### `scripts/split_podcast_by_markers.py`

读取媒体信息、估算分段、执行 `ffmpeg` 拆分，并校验输出文件大小。

### `references/marker-guidelines.md`

提供时间轴格式和切点选择规则；当用户给的是章节列表、shownotes、口播提纲时，按这里的格式整理后再喂给脚本。
