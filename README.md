# PaperLens

> 论文论证透镜 —— 将英文论文 PDF 转换为**英中对照 + 论证结构批注**的单文件 HTML 阅读页面。
> Python 包名为 `paperref`，安装后提供 `paperlens` 命令行入口。

PaperLens 采用「确定性抽取 + 结构化 LLM 调用 + 模板渲染」的分层架构：
英文原文由 PyMuPDF 抽取，页面版式由 Jinja2 模板固定，LLM 仅输出结构化
JSON（译文、批注、原文引用片段），从而在保证原文零改写的前提下，
显著降低模型输出量与端到端耗时。

**默认模型服务商为 DeepSeek**（`deepseek-chat`），配置密钥后即可调用；
同时兼容任意 OpenAI 兼容服务（DeepSeek / 通义 / Moonshot / 智谱 / OpenAI /
本地 vLLM），可通过参数或环境变量切换。

## 特性

- **双栏 PDF 解析**：还原双栏阅读顺序，过滤页眉页脚 / 版权信息 / 参考文献，修复跨栏断词；按编号深度识别章节层级，导航只展示一级章节。
- **英文扫描页 OCR**：逐页判断文字层是否可用，扫描页由本机识别并在正文标注 OCR 来源。文字页和扫描页可混排。
- **图表、公式与原页**：文字版 PDF 中可定位的图表和独立公式按原貌截取，插在相邻段落旁。点击页码可展开原页，点击图片可放大或切换到实际大小。图片内嵌在 HTML 中，可离线阅读。
- **表格与公式复用**：可展开结构清晰的表格、复制到电子表格或下载 CSV。简单独立公式可复制 LaTeX。原图始终保留，方便逐项核对。
- **两阶段批注**：Pass 1 抽取全文论证骨架、章节中文名与五步论证链；Pass 2 逐段生成译文、五维高亮与批注，并引用骨架节点形成论证链。
- **原文零改写**：LLM 不复制原文、不输出 HTML；高亮以原文子串（quote）回填，定位失败自动丢弃并计数。
- **并发与缓存**：Pass 2 基于 `asyncio` 并发执行，段落级内容哈希缓存支持增量重跑（重跑命中缓存不产生费用）。
- **可观测性**：记录每次调用的 token 用量、耗时与重试次数，汇总展示于页面页脚。
- **Mock 模式**：无需 API key 即可跑通全流程，并支持并发耗时基准测试（`--bench`）。

## 架构

```
paper.pdf
   │  extract.py        PyMuPDF 文字抽取 / 本地 OCR / 图表公式截图 / 原页预览
   ▼
PaperDoc                段落、原页和图表，只有提取的文字进入模型提示词
   │  prompts.py + llm.py
   │    Pass 1：全文 → 论证骨架 + 章节译名 + 论证链 JSON（1 次调用，串行）
   │    Pass 2：逐段 → 译文 + 高亮片段 + 批注 JSON（N 次调用，并发）
   ▼
AnnotationSet           （quote 为原文子串，不含 HTML）
   │  markup.py         片段定位回填 / HTML 转义 / 重叠处理
   │  render.py + templates/   Jinja2 渲染，版式只维护一份
   ▼
out/<论文名>.html
```

核心约束：**LLM 永不重写英文原文，也不输出 HTML。** 模型只负责：
中文译文、原文片段的维度归类、段落与论证骨架的关联。

该设计的收益：

| 关注点 | 实现方式 |
|---|---|
| 输出 token | 原文、CSS/JS、HTML 脚手架均不由模型产出，输出量约降低 42% |
| 高亮准确性 | quote 必须匹配原文子串，三级容错定位（精确 / 归一化 / 模糊），失败丢弃并计数 |
| 批注一致性 | Pass 2 注入全文骨架，`supports` 字段引用真实节点 id，批注连成论证链 |
| 增量更新 | 改样式不调模型；改单段只重跑该段（内容哈希缓存） |
| 可评测性 | 高亮覆盖率、丢弃率、逐段 token 数均可统计 |

## 安装

要求 Python 3.9+。

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -e .
```

安装后当前环境内可直接使用 `paperlens` 命令与 `paperref` 包，**无需设置
PYTHONPATH**。不想安装时也可从源码运行：设置 `PYTHONPATH=src` 后执行
`python -m paperref.cli`。

### 英文扫描件

在项目根目录使用现有虚拟环境即可。若系统已经安装了 Tesseract 英文数据，也可将
`TESSDATA_PREFIX` 指向包含 `eng.traineddata` 的目录。项目会优先使用该环境变量，
然后查找项目的 `.cache/tessdata/`，最后尝试 PyMuPDF 的系统路径探测。

新克隆的项目不带语言包。需要时在项目根目录用 PowerShell 下载一次官方英文数据，
不修改全局 Python 环境。运行时程序不会自动联网下载。

```powershell
$dir = New-Item -ItemType Directory -Force -Path '.\.cache\tessdata'
$file = Join-Path $dir.FullName 'eng.traineddata'
if (-not (Test-Path -LiteralPath $file)) {
    Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/eng.traineddata' -OutFile $file
}
if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne '7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2') {
    throw '英文 OCR 数据与 tessdata_fast 4.1.0 不一致，请检查文件。'
}
```

正常运行原命令即可。首轮未识别出文字或英文词占比偏低时，会尝试调整方向或渲染分辨率，最多重试一次。
重试仍不理想时，请按页面提示核对原页。缺少语言包或识别失败的页面仍能查看，其他页照常处理。
OCR 和图片裁剪均在本机完成，真实翻译时识别出的正文会发送给配置的模型服务。
全篇没有可批注正文时，仍可浏览原页和提取到的表格、公式，无需初始化模型客户端。

### 从阅读页复制表格和公式

用原命令重新生成 HTML，在截图下展开相应面板。没有正文的页面可在“原页预览”中展开面板。

- 选择“复制表格 (TSV)”后可直接粘贴到 Excel。选择“下载 CSV”可保存带 UTF-8 BOM 的文件。为避免表格软件将单元格当成公式执行，两种导出都会给疑似公式的文本加上前导单引号，普通负数保留原值。
- 选择“复制 LaTeX”可获得不含数学定界符的表达式，例如 `E = mc^{2}`。请对照截图核对符号和上下标。
- 浏览器限制自动复制时，页面会选中文本，按 `Ctrl+C` 即可手动复制。提取和导出均可离线进行，图片、单元格和公式转写不会额外提交给模型。

## 配置密钥

复制模板文件并填入你自己的密钥：

```bash
cp .env.example .env      # Windows PowerShell: Copy-Item .env.example .env
```

编辑 `.env`，将 `PAPERREF_API_KEY=your_api_key` 替换为真实密钥
（DeepSeek 密钥在 platform.deepseek.com 创建）。`.env` 已被 `.gitignore`
排除，**不会进入 git 仓库**；已存在的同名环境变量优先于 `.env`。

## 快速开始

### 运行
```bash
python -m paperref.cli $FilePrompt$ --concurrency 8 --model deepseek-flash --no-thinking
```
安装依赖、配置密钥后点击运行即可 （默认deepseek-flash，关闭思考模式）

### 验证与测试
**Mock 模式（无需 API key，验证全流程）：**

```bash
paperlens paper.pdf --provider mock
```

此模式会实际抽取 PDF、执行所需的本地 OCR 和页面渲染，译文与论证分析为模拟数据。
回归测试使用临时生成的 PDF，不访问模型服务。真实 OCR 用例需要项目目录下的英文数据。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

不指定 `-o` 时，输出自动命名为 `out/<输入文件名>.html`，多篇论文互不覆盖。

**并发基准测试：**

```bash
paperlens paper.pdf --provider mock --bench
```

依次以 1 / 2 / 4 / 8 / 16 并发运行，打印墙钟时间与加速比。



## 配置参考

### 环境变量 / .env

不设置任何厂商参数时，默认使用 DeepSeek，只需配置 API key。

| 变量 | 说明 | 默认值 |
|---|---|---|
| `PAPERREF_API_KEY` | API 密钥（真实调用必填） | 空 |
| `PAPERREF_BASE_URL` | OpenAI 兼容 API 地址 | `https://api.deepseek.com/v1` |
| `PAPERREF_MODEL` | 模型名 | `deepseek-flash` |

### 预置厂商（`--provider`）

| 取值 | base_url | 默认模型 |
|---|---|---|
| `deepseek`（默认） | `https://api.deepseek.com/v1` | `deepseek-chat` |
| `dashscope` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| `moonshot` | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` |
| `zhipu` | `https://open.bigmodel.cn/api/paas/v4` | `glm-4-flash` |
| `openai` | `https://api.openai.com/v1` | `gpt-4o-mini` |
| `local` | `http://127.0.0.1:8000/v1` | `qwen2.5-7b-instruct` |
| `mock` | 本地模拟，不发请求 | — |

`--base-url` 与 `--model` 可覆盖预置值，接入任意 OpenAI 兼容服务。

### 命令行参数

| 参数 | 说明 | 默认值 |
|---|---|---|
| `pdf` | 输入 PDF 路径（位置参数） | 必填 |
| `-o, --out` | 输出 HTML 路径 | `out/<输入文件名>.html` |
| `--course` | 课程信息，显示在页头 | 空 |
| `--title` | 覆盖自动识别的论文标题 | 空 |
| `--provider` | 预置厂商或 `mock` | 环境变量配置（默认 DeepSeek） |
| `--concurrency` | Pass 2 并发请求数 | `8` |
| `--limit` | 只处理前 N 段（调试） | 全部 |
| `--bench` | 并发基准测试模式 | 关闭 |
| `--mock-tps` | mock 模式模拟的生成速度（token/s） | `25` |
| `--no-thinking` | 关闭模型思考模式（deepseek-flash 等默认开启思考的模型建议加上） | 关闭 |
| `--no-cache` | 使用隔离缓存目录（不复用默认缓存） | 关闭 |
| `--model-xxxx` |选择调用的模型| deepseek-flash |

## 项目结构

```
src/paperref/
  extract.py     PDF 结构化抽取（双栏还原、噪声过滤、章节层级、跨栏续接）
  ocr.py         英文扫描页检测、识别、低质量重试与段落重组
  visuals.py     图表与公式定位、表格单元格提取、截图与原页渲染
  formula.py     根据原生字符、字号与基线转写简单公式
  schema.py      Pydantic 数据契约（全项目唯一的接口定义）
  prompts.py     两个 Pass 的提示词模板与组装逻辑
  llm.py         API 客户端（并发 / 重试 / 记账 / .env 加载）与 MockClient
  markup.py      quote 定位回填（精确 / 归一化 / 模糊三级匹配）
  render.py      Jinja2 渲染
  pipeline.py    流水线编排（抽取 → Pass 1 → Pass 2 并发 → 渲染）
  cli.py         命令行入口（含 --bench）
templates/
  page.html.j2   页面结构模板
  style.css      页面样式
  app.js         图例过滤 / 滚动进度 / 章节导航（scrollspy）
time_model.py    耗时对比模型（纯公式推导，无需调用 API）
pyproject.toml   包定义与入口（pip install -e .）
.env.example     密钥配置模板（复制为 .env 使用）
```

`.gitignore` 已排除 `.venv/`、`.idea/`、`.env`、`.cache*/`、`out/` 等
本机产物，仓库只包含源码、模板与文档。

## 性能

单次调用耗时 ≈ 首 token 延迟（TTFT）+ 输出 token 数 / 生成速度。
以一篇 26 段的论文为基准（生成速度 21 tok/s），由 `time_model.py` 估算：

| 方案 | 调用次数 | 输出 token | 墙钟 |
|---|---|---|---|
| 整篇 HTML 一次生成 | 1 | 21,594 | 17.1 min |
| 本项目，并发 1 | 27 | 12,473 | 10.4 min |
| 本项目，并发 4 | 27 | 12,473 | 3.2 min |
| 本项目，并发 8 | 27 | 12,473 | 2.1 min |
| 本项目，并发 8 + 缓存全命中 | 27 | 0 | < 1 s |

提速来源可拆解为：**减少输出 ≈ 1.7×** × **并发 ≈ 5.0×** ≈ **8.2×**。

耗时公式：

```
wall_clock ≈ T_pass1 + ceil(N_para / concurrency) × T_para + T_render
```

Mock 模式实测（`--mock-tps 25`，26 段）墙钟约 105 s，与公式预测吻合。
并发基准显示加速比在并发数达到段落批次数后趋于饱和，
因此并发上限建议设为段落数量级，真实 API 下另受服务端限流约束。

运行 `python time_model.py` 可复现上表，修改文件头部参数即可按实际样本重算。

## 质量保障

- **高亮定位校验**：quote 定位失败自动丢弃并计数，页面页脚展示丢弃数。
- **结构校验**：所有模型输出经 Pydantic 校验；骨架校验失败时降级为空骨架，不中断流程。
- **单段容错**：某段调用失败仅跳过该段，不影响其余段落。
- **输出安全**：Jinja2 自动转义 + 代码侧片段回填，杜绝标签错配与注入。
- **坏 JSON 重试**：模型输出解析失败时自动退避重试，而非直接中断。

## 已知局限

- 英文 OCR 可能误读低清、倾斜、手写内容或数学符号。扫描页中的图表、公式请直接查看原页。
- 文字页支持规则网格表、部分对齐清晰的无框表，以及简单横排独立公式。合并单元格、堆叠分式和难以判断的符号通常只保留截图。行内公式和密集矢量图有时需查看原页。提取值和转写结果用于辅助阅读，引用前请核对原文。
- 参考文献与致谢默认从批注正文中截断。完整 HTML 仍包含这些原页，分享前请检查原文内容。使用 `--limit` 截取部分段落时只嵌入相关整页。
- 每张原页预览在同一分辨率下选取 PNG 与 JPEG 中体积较小的一种。长文档或照片较多时 HTML 仍可能较大，扫描页识别和重试也需要额外时间。
- 段落切分依赖版面特征，极端排版（三栏、侧边注）可能需调整 `extract.py` 中的阈值。
