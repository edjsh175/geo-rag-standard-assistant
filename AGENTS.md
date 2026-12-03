# GeoAI 规划合规审查系统（ragAI知识库）工作指南

默认中文回复，代码、命令与路径保留原文。

## 文档与架构入口

- 系统整体架构与 4 大能力域：`docs/architecture/SYSTEM-ARCHITECTURE-AND-DOMAINS.md`
- 选址合规核心产品规格：`docs/prd/PRD-v1-site-selection-compliance.md`
- 实验评估报告：`docs/thesis/EXPERIMENTS-REPORT.md`

## 核心工程边界

- **工作台与地图引擎**：2D OpenLayers 为选址合规审查主工作台；3D Cesium 模块（`frontend/src/components/CesiumGlobe.tsx`、`frontend/src/gis/cesiumRuntime.ts`）已冻结，勿随意改动。
- **Agent 主循环**：保持自主规划循环（`Controller -> Tool -> Observation`），避免退化为硬编码工作流；通过后端确定性守卫（`ParameterGroundingGuard`、`GeoQueryValidator`、`GeometryRefStore`）保证参数接地与空间计算精度。
- **本地运行时环境**：
  - 本机 Ollama 模型目录位于 `D:\shl\ai-model`，命令行启动本地服务时需设置 `OLLAMA_MODELS=D:\shl\ai-model`（Embedding 模型：`qwen3-embedding:4b-q4_K_M`）。
  - PostgreSQL（PostGIS + pgvector）与 MySQL 为后端启动必需依赖；文档上传无 Celery worker 时已支持进程内异步回退，但真实上传原文仍依赖 MinIO。

## 变更验收命令

- **后端全量测试**：
  `.\Backend\.venv\Scripts\python.exe -m pytest Backend/tests -q`
- **前端检查与构建**（在 `frontend/` 下）：
  `npm run test:unit`、GIS 专项单测（如 `npx vitest run src/gis/basemapFallback.test.ts src/gis/frontendExecutor.batchRender.test.ts`）、`npm run lint` 与 `npm run build`
