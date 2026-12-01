# 80era MVP 开发说明

## 本次代码范围

本次生成的是可启动的前端 UI MVP 与 WebView2 WPF 宿主骨架，不是完整短剧生产软件。

### 已实现

- 桌面工作台布局与导航
- 工作台首页
- 项目管理列表与创建交互（创建需后端 API）
- 八大生产模块页面框架
- 模型中心 Provider 状态展示框架
- 任务中心空状态和 API 连接状态
- 运行模式切换（后端 PUT 成功后才标记已保存）
- FastAPI API Client
- WPF WebView2 宿主基础代码

### 尚未实现

- 登录、用户权限和多用户隔离
- 文件导入与 TXT/DOCX/MD 解析
- ComfyUI/Ollama Provider 真实适配器
- 云端模型真实调用
- 任务队列与任务进度推送
- 图像/视频/音频生成
- 时间轴剪辑与 FFmpeg 渲染
- 发布平台 API

## 开发顺序

1. 在本地安装 Node.js LTS 与 .NET 8 SDK。
2. 启动 React 前端并确认 UI。
3. 启动第一阶段 FastAPI 服务。
4. 根据 OpenAPI 契约对齐项目、运行模式、Provider、模型和任务字段。
5. 将 WebView2 宿主切换到生产静态资源。
6. 通过受控 WebView2 消息桥实现文件打开与保存。
7. 开始逐个实现模块业务。
