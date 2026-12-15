<#
.SYNOPSIS
    本地预览 AgentHub 展示站点（模拟 GitHub Pages 项目子路径 /AgentHub/）。

.DESCRIPTION
    1) 同步 status.json 到 status.js / index.html / README；
    2) 把 docs/website/ 组装到 .preview/AgentHub/；
    3) 从 docs/assets 复制架构图与截图（以及存在的演示录像）到预览产物；
    4) 用 Python 自带的 http.server 起一个本机静态服务。

    图片只进预览产物，不写回 docs/website/assets/img，避免本地预览污染源码树。

    默认地址：http://127.0.0.1:8080/AgentHub/

.EXAMPLE
    pwsh docs/website/preview.ps1
    pwsh docs/website/preview.ps1 -Port 8090
    pwsh docs/website/preview.ps1 -Root            # 不加 /AgentHub/ 前缀，直接看站点根
#>
[CmdletBinding()]
param(
    [int]$Port = 8080,
    [switch]$Root,
    [switch]$NoServe
)

$ErrorActionPreference = 'Stop'

# 站点位于 docs/website/：docs 目录是它的父目录，仓库根再往上一层。
# 用 VERSION.json 定位仓库根，站点层级再变也不会读错 docs/assets。
$docsRoot = Split-Path -Parent $PSScriptRoot
$repoRoot = $docsRoot
while ($repoRoot -and -not (Test-Path -LiteralPath (Join-Path $repoRoot 'VERSION.json'))) {
    $repoRoot = Split-Path -Parent $repoRoot
}
if (-not $repoRoot) { throw "未能从 $PSScriptRoot 向上找到 VERSION.json" }
$assetsSrc = Join-Path $repoRoot 'docs/assets'
$stageRoot = Join-Path $PSScriptRoot '.preview'
$stageDir = if ($Root) { Join-Path $stageRoot 'site' } else { Join-Path $stageRoot 'AgentHub' }

Write-Host "[1/4] 同步展示状态（docs/website/status.json → status.js / index.html / README）..." -ForegroundColor Cyan
$python = (Get-Command python -ErrorAction SilentlyContinue)
if ($python) {
    & $python.Source (Join-Path $PSScriptRoot 'scripts/showcase_sync.py')
    if ($LASTEXITCODE -ne 0) { Write-Warning '状态同步未通过校验，页面可能显示旧数字。' }
}
else {
    Write-Warning '未找到 python，跳过状态同步。'
}

Write-Host "[2/4] 组装预览目录 $stageDir ..." -ForegroundColor Cyan
if (Test-Path -LiteralPath $stageDir) { Remove-Item -LiteralPath $stageDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stageDir | Out-Null
$skip = @('.preview', '.shots', 'preview.ps1', 'README.md', '.gitignore', 'scripts')
Get-ChildItem -LiteralPath $PSScriptRoot -Force |
    Where-Object { $skip -notcontains $_.Name } |
    ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $stageDir -Recurse -Force }
Remove-Item -LiteralPath (Join-Path $stageDir '.gitignore') -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath (Join-Path $stageDir 'assets/img/.gitignore') -Force -ErrorAction SilentlyContinue

# 图片与录像只在预览产物里出现：不往 docs/website/assets/img 复制副本，
# 否则源码树会被本地预览污染（doctor 会把它们当成源码漂移）。
Write-Host "[3/4] 从 docs/assets 复制架构图与截图到预览产物 ..." -ForegroundColor Cyan
$stageImg = Join-Path $stageDir 'assets/img'
New-Item -ItemType Directory -Force -Path $stageImg | Out-Null
$needed = @(
    'agenthub-architecture.png',
    'agenthub-workbench.jpg',
    'agenthub-testing.jpg'
)
foreach ($name in $needed) {
    $src = Join-Path $assetsSrc $name
    if (Test-Path -LiteralPath $src) {
        Copy-Item -LiteralPath $src -Destination (Join-Path $stageImg $name) -Force
    }
    else {
        Write-Warning "缺少 $name（来自并行任务或后续提交），页面会显示为破图占位。"
    }
}

$mediaSrc = Join-Path $assetsSrc 'agenthub-demo.mp4'
if (Test-Path -LiteralPath $mediaSrc) {
    $mediaDir = Join-Path $stageDir 'assets/media'
    New-Item -ItemType Directory -Force -Path $mediaDir | Out-Null
    Copy-Item -LiteralPath $mediaSrc -Destination (Join-Path $mediaDir 'agenthub-demo.mp4') -Force
    Write-Host '      已复制演示录像 agenthub-demo.mp4' -ForegroundColor DarkGray
}
else {
    Write-Host '      仓库内没有 agenthub-demo.mp4，演示区块会在页面上自动隐藏。' -ForegroundColor DarkGray
}

$url = if ($Root) { "http://127.0.0.1:$Port/" } else { "http://127.0.0.1:$Port/AgentHub/" }
Write-Host "[4/4] 站点已就绪：$url" -ForegroundColor Green
Write-Host "      按 Ctrl+C 结束预览。" -ForegroundColor DarkGray

if ($NoServe) { return }

$python = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $python) { throw '未找到 python，可用任意静态服务器指向 ' + $stageRoot }

Push-Location $stageRoot
try {
    if ($env:AGENTHUB_PREVIEW_OPEN -ne '0') {
        Start-Process $url | Out-Null
    }
    & $python.Source -m http.server $Port --bind 127.0.0.1 --directory $stageRoot
}
finally {
    Pop-Location
}