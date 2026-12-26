# 学习辅助平台（HCIProject）

本地优先的 AI 辅助学习工作台：导入多格式学习资料后，在同一空间内完成原文阅读、精细批注、所见即所得笔记、AI 助教问答、知识星空图梳理与学科工具练习。

> 不配置 AI API 也能完整使用资料导入、阅读、批注、所见即所得笔记和函数绘图；接入 OpenAI 兼容 API 后启用流式 AI 助教、跨章节知识星空抽取与英语词汇拆解。

---

## 一、核心功能概览

应用包含三个主页面，桌面端统一通过左侧导航栏切换（窄屏自动折回顶栏）：

1. **课程与阅读工作台（`/`）**
   - **课程与资料管理**：创建/删除课程，导入、移动、删除资料，支持 Markdown、TXT、PDF、DOCX、PPTX（原文件保留，支持全文检索）。
   - **多格式阅读**：PDF 原版面自绘播放（PDF.js，支持自定义缩放百分比与适应宽度）；DOCX/PPTX 自动转为 PDF 播放；Markdown/TXT 渲染正文与数学公式（KaTeX）。
   - **选区气泡与精细批注**：划选文字或 PDF 框选图表，就地弹出「引用 / 记入笔记 / 批注 / 入词库」气泡；文字批注采用不遮挡阅读的亮黄底色高亮，图片/表格框选采用边框高亮，并保留侧边批注徽标。
   - **所见即所得笔记**：类 Word 直接编辑体验（加粗、高亮、标题、列表、撤销、自动保存、导出 `.md`）；从原文记入笔记时自动附带右下角来源小气泡，单击一键跳回对应原文段落或 PDF 页码。
   - **流式多模态 AI 助教**：单资料多独立对话、SSE 流式输出、实时同步当前阅读页内容；支持 `Ctrl+V` 粘贴剪贴板截图、PDF 区域框选提问与可核对原文引用跳转。
2. **知识星空图（`/sky`）**
   - 基于 Three.js 的三维知识星图，支持每门课程独立查看，进度由真实阅读、笔记与理解检查记录实时驱动；
   - 支持 **AI 跨章节整书知识点抽取**（DAG 去环校验与 SQLite 缓存）、节点简介查看与一键跳回工作台对应章节，内置 4 步可跳过聚光灯新手引导。
3. **学习工具（`/tools`）**
   - **函数图像工具**：多曲线绘制、微积分/极值计算与交互画布；
   - **英语词汇本**：支持阅读页划选或工具页直接输入英文单词/句子，由 AI 拆解音标、词性、词根词缀、释义与例句并自动入库，支持卡片背诵与浏览器语音朗读。
4. **统一设置弹窗**：点击左下/左上头像打开，集中管理个人档案、OpenAI 兼容 API 配置、阅读偏好与学习数据管理。

---

## 二、系统基本配置与运行环境

### 1. 基础环境（必需）
- **操作系统**：Windows 10/11（推荐）、macOS 或 Linux
- **Python**：Python `3.10` 及以上（已验证 Python 3.12 / 3.13）
- **浏览器**：现代 Chromium / Edge / Firefox / Safari 浏览器

### 2. 可选系统组件（按需）
- **DOCX / PPTX 转 PDF 播放**：
  - Windows：安装本机 Microsoft Office（Word / PowerPoint），`requirements.txt` 会自动安装 `pywin32`；
  - Linux / macOS：安装 `LibreOffice`（`soffice`），后端会自动调用无头转换。
- **扫描版 PDF 的 OCR 识别**：
  - 安装 Tesseract OCR 及简体中文语言包（默认 `chi_sim+eng`，可通过环境变量 `LEARN_OCR_LANG` 调整）；缺少引擎时文本型 PDF 与其他格式不受影响。

---

## 三、安装与快速启动（助教运行检查指南）

### 1. 安装依赖
在项目根目录打开终端执行：

```bash
pip install -r requirements.txt
```

### 2. 启动方式（任选其一）

- **方式 A（推荐，命令行启动并访问浏览器）**：
  ```bash
  python -m app.cli serve --host 127.0.0.1 --port 5000
  ```
  启动后浏览器访问：`http://127.0.0.1:5000`
- **方式 B（一键启动脚本，自动拉起浏览器）**：
  ```bash
  python launcher/launcher.py
  ```
  Windows 也可直接双击 `launcher/start.bat`。
- **方式 C（原生桌面窗口）**：
  ```bash
  python launcher/desktop.py
  ```

### 3. 配置 AI 接口（可选）
1. 启动后点击工作台左上角头像打开 **「工作台设置」→「API 配置」**；
2. 选择内置服务商（如 DeepSeek / OpenAI 等）或填写任意 OpenAI 兼容接口的 `Base URL`、`API Key` 与模型名称，保存即可使用 AI 对话、知识星空 AI 抽取与英语拆词入库。
3. 常用环境变量（可选，默认无需设置）：
   - `LEARN_DB`：自定义 SQLite 数据库路径（默认 `db/learning.db`）
   - `LEARN_LIBRARY_DIR`：自定义本地资料库扫描目录（默认 `library/`）
   - `LEARN_OCR_LANG`：OCR 语言包（默认 `chi_sim+eng`）

### 4. 运行自动化测试（可选）
```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

---

## 四、项目目录与开发文档

- `app/`：Flask 后端（`web.py`、`store.py`、`chapter_chat.py`、`sky.py`、`vocab.py`、`parsers.py` 等）、Jinja2 模板（`templates/`）与前端静态资源（`static/`，含离线 `vendor/` 依赖：KaTeX、PDF.js、Three.js）。
- `launcher/`：一键启动与桌面窗口入口。
- `deploy/`：Docker Compose + Caddy 线上部署模板。
- `tests/`：后端单元测试与 Playwright 浏览器端到端测试。
- `docs/`：[数据库与建库](docs/DATABASE.md)、[系统架构](docs/ARCHITECTURE.md)、[核心契约](docs/CONTRACTS.md)、[贡献规范](docs/CONTRIBUTING.md)。

> 本地数据与密钥（`db/learning.db`、`db/api_config.json`、`db/originals/`、`db/backups/` 及 `library/` 中用户资料）均不纳入版本控制。
