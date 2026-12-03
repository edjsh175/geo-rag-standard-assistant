<#
.SYNOPSIS
One-click startup and health-check script for the GeoAI Site Selection Compliance Review stack.

.DESCRIPTION
Checks PostgreSQL (5432) and MySQL (3306), ensures Ollama (11434) is running with OLLAMA_MODELS
pointing to the local model store, inspects optional Redis (6379) and MinIO (9000), and starts
FastAPI backend (:8000) and Vite frontend (:3000) in dedicated terminal windows if not already up.
#>

param(
    [string]$OllamaModelsDir = "D:\shl\ai-model",
    [string]$OllamaExe = "C:\Users\shl\AppData\Local\Programs\Ollama\ollama.exe",
    [string]$ExpectedEmbeddingModel = "qwen3-embedding:4b-q4_K_M",
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 3000
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendDir = Join-Path $RepoRoot "Backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$BackendPython = Join-Path $BackendDir ".venv\Scripts\python.exe"

function Test-PortListening {
    param([int]$Port)
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    return $null -ne $conn
}

function Wait-ForPort {
    param(
        [int]$Port,
        [int]$TimeoutSeconds = 30
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-PortListening -Port $Port) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

Write-Host "=== GeoAI 一键启动与环境自检 ===" -ForegroundColor Cyan
Write-Host "仓库根目录: $RepoRoot"

# 1. Check required databases: PostgreSQL (5432) and MySQL (3306)
$pgUp = Test-PortListening -Port 5432
$mysqlUp = Test-PortListening -Port 3306

if (-not $pgUp) {
    Write-Host "[ERROR] PostgreSQL (5432) 未运行。请先启动本地 PostgreSQL 服务（需含 PostGIS 与 pgvector）。" -ForegroundColor Red
}
if (-not $mysqlUp) {
    Write-Host "[ERROR] MySQL (3306) 未运行。Backend 启动强依赖 MySQL 标准目录库，请先启动 MySQL 服务。" -ForegroundColor Red
}
if (-not ($pgUp -and $mysqlUp)) {
    exit 1
}
Write-Host "[OK] PostgreSQL (:5432) 与 MySQL (:3306) 已就绪" -ForegroundColor Green

# 2. Ensure Ollama (11434) with OLLAMA_MODELS
$ollamaStatus = "已运行"
if (-not (Test-PortListening -Port 11434)) {
    if (-not (Test-Path $OllamaExe)) {
        Write-Host "[WARN] 未找到 Ollama 可执行文件: $OllamaExe，向量检索将退化为纯关键词。" -ForegroundColor Yellow
        $ollamaStatus = "未找到"
    } else {
        Write-Host "[START] 启动 Ollama (OLLAMA_MODELS=$OllamaModelsDir)..." -ForegroundColor Yellow
        $ollamaCmd = "set `"OLLAMA_MODELS=$OllamaModelsDir`" && `"$OllamaExe`" serve"
        Start-Process -FilePath "cmd.exe" -ArgumentList "/k", $ollamaCmd -WindowStyle Normal | Out-Null
        if (Wait-ForPort -Port 11434 -TimeoutSeconds 20) {
            $ollamaStatus = "新启动"
        } else {
            Write-Host "[WARN] Ollama 11434 端口启动超时。" -ForegroundColor Yellow
            $ollamaStatus = "启动超时"
        }
    }
}

$embeddingReady = $false
if (Test-PortListening -Port 11434) {
    try {
        $tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 5
        $modelNames = @($tags.models | ForEach-Object { $_.name })
        if ($modelNames -contains $ExpectedEmbeddingModel) {
            $embeddingReady = $true
            Write-Host "[OK] Ollama (:11434) 已加载模型: $ExpectedEmbeddingModel" -ForegroundColor Green
        } else {
            Write-Host "[WARN] Ollama 已监听但未检测到 $ExpectedEmbeddingModel，当前模型: $($modelNames -join ', ')" -ForegroundColor Yellow
        }
    } catch {
        Write-Host "[WARN] 查询 Ollama /api/tags 失败: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

# 3. Optional runtime services: Redis (6379) & MinIO (9000)
$redisUp = Test-PortListening -Port 6379
$minioUp = Test-PortListening -Port 9000
Write-Host ($(if ($redisUp) { "[OK] Redis (:6379) 已运行（访客演示额度 & Celery 队列可用）" } else { "[INFO] Redis (:6379) 未运行：不影响管理员登录与选址审查；访客演示额度将为 0" })) -ForegroundColor $(if ($redisUp) { "Green" } else { "Gray" })
Write-Host ($(if ($minioUp) { "[OK] MinIO (:9000) 已运行（新规范 PDF 上传可用，支持进程内索引回退）" } else { "[INFO] MinIO (:9000) 未运行：不影响已有标准与 GeoJSON 选址审查；仅影响文档原文上传" })) -ForegroundColor $(if ($minioUp) { "Green" } else { "Gray" })

# 4. Start FastAPI Backend (:8000)
$backendStatus = "已运行"
if (-not (Test-PortListening -Port $BackendPort)) {
    if (-not (Test-Path $BackendPython)) {
        Write-Host "[ERROR] 未找到后端虚拟环境: $BackendPython" -ForegroundColor Red
        exit 1
    }
    Write-Host "[START] 启动 FastAPI 后端 (:$BackendPort)..." -ForegroundColor Yellow
    $backendCmd = "cd /d `"$BackendDir`" && `"$BackendPython`" -m uvicorn main:app --host 127.0.0.1 --port $BackendPort"
    Start-Process -FilePath "cmd.exe" -ArgumentList "/k", $backendCmd -WindowStyle Normal | Out-Null
    if (Wait-ForPort -Port $BackendPort -TimeoutSeconds 30) {
        $backendStatus = "新启动"
    } else {
        Write-Host "[ERROR] 后端 :$BackendPort 启动超时，请查看后端启动窗口日志。" -ForegroundColor Red
        exit 1
    }
}

$healthOk = $false
foreach ($path in @("/api/health", "/health")) {
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$BackendPort$path" -TimeoutSec 5
        $healthOk = $true
        Write-Host "[OK] 后端健康检查通过 ($path)" -ForegroundColor Green
        break
    } catch {
        continue
    }
}
if (-not $healthOk) {
    Write-Host "[WARN] 后端端口已监听，但 /api/health 与 /health 均未返回 200（可能仍在初始化）。" -ForegroundColor Yellow
}

# 5. Start Vite Frontend (:3000)
$frontendStatus = "已运行"
if (-not (Test-PortListening -Port $FrontendPort)) {
    Write-Host "[START] 启动 Vite 前端 (:$FrontendPort)..." -ForegroundColor Yellow
    $frontendCmd = "cd /d `"$FrontendDir`" && npm run dev -- --port $FrontendPort"
    Start-Process -FilePath "cmd.exe" -ArgumentList "/k", $frontendCmd -WindowStyle Normal | Out-Null
    if (Wait-ForPort -Port $FrontendPort -TimeoutSeconds 30) {
        $frontendStatus = "新启动"
    } else {
        Write-Host "[ERROR] 前端 :$FrontendPort 启动超时，请查看前端启动窗口日志。" -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "[OK] 前端 (:$FrontendPort) 已运行" -ForegroundColor Green
}

# 6. Summary table
$summary = @(
    [PSCustomObject]@{ Service = "PostgreSQL/PostGIS"; Port = 5432; Status = "Listening"; Required = "Yes" }
    [PSCustomObject]@{ Service = "MySQL"; Port = 3306; Status = "Listening"; Required = "Yes" }
    [PSCustomObject]@{ Service = "Ollama Embedding"; Port = 11434; Status = "$ollamaStatus (ModelReady=$embeddingReady)"; Required = "Recommended" }
    [PSCustomObject]@{ Service = "FastAPI Backend"; Port = $BackendPort; Status = "$backendStatus (Health=$healthOk)"; Required = "Yes" }
    [PSCustomObject]@{ Service = "Vite Frontend"; Port = $FrontendPort; Status = $frontendStatus; Required = "Yes" }
    [PSCustomObject]@{ Service = "Redis"; Port = 6379; Status = $(if ($redisUp) { "Listening" } else { "Stopped" }); Required = "Optional" }
    [PSCustomObject]@{ Service = "MinIO"; Port = 9000; Status = $(if ($minioUp) { "Listening" } else { "Stopped" }); Required = "Optional" }
)

Write-Host "`n=== 服务就绪汇总 ===" -ForegroundColor Cyan
$summary | Format-Table -AutoSize
Write-Host "前端工作台: http://localhost:$FrontendPort" -ForegroundColor Cyan
Write-Host "后端 API 文档: http://127.0.0.1:$BackendPort/docs" -ForegroundColor Cyan
