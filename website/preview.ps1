<#
.SYNOPSIS
    本地预览 AgentHub 展示站点（模拟 GitHub Pages 项目子路径 /AgentHub/）。

.DESCRIPTION
    1) 从 docs/assets 复制架构图与截图到 website/assets/img（仓库不提交副本）；
    2) 把 website/ 组装到 .preview/AgentHub/；
    3) 用 Python 自带的 http.server 起一个本机静态服务。

    默认地址：http://127.0.0.1:8080/AgentHub/

.EXAMPLE
    pwsh website/preview.ps1
    pwsh website/preview.ps1 -Port 8090
    pwsh website/preview.ps1 -Root            # 不加 /AgentHub/ 前缀，直接看站点根
#>
[CmdletBinding()]
param(
    [int]$Port = 8080,
    [switch]$Root,
    [switch]$NoServe
)

$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$assetsSrc = Join-Path $repoRoot 'docs/assets'
$imgDir = Join-Path $PSScriptRoot 'assets/img'
$stageRoot = Join-Path $PSScriptRoot '.preview'
$stageDir = if ($Root) { Join-Path $stageRoot 'site' } else { Join-Path $stageRoot 'AgentHub' }

Write-Host "[1/3] 复制 docs/assets 图片到 website/assets/img ..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $imgDir | Out-Null
$needed = @(
    'agenthub-architecture.png',
    'agenthub-workbench.jpg',
    'agenthub-testing.jpg'
)
foreach ($name in $needed) {
    $src = Join-Path $assetsSrc $name
    $dst = Join-Path $imgDir $name
    if (Test-Path -LiteralPath $src) {
        Copy-Item -LiteralPath $src -Destination $dst -Force
    }
    elseif (Test-Path -LiteralPath $dst) {
        Write-Host "      使用本地已有的 $name（尚未合并进 docs/assets）" -ForegroundColor DarkYellow
    }
    else {
        Write-Warning "缺少 $name（来自并行任务或后续提交），页面会显示为破图占位。"
    }
}

Write-Host "[2/3] 组装预览目录 $stageDir ..." -ForegroundColor Cyan
if (Test-Path -LiteralPath $stageDir) { Remove-Item -LiteralPath $stageDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $stageDir | Out-Null
$skip = @('.preview', '.shots', 'preview.ps1', 'README.md', '.gitignore')
Get-ChildItem -LiteralPath $PSScriptRoot -Force |
    Where-Object { $skip -notcontains $_.Name } |
    ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $stageDir -Recurse -Force }
Remove-Item -LiteralPath (Join-Path $stageDir '.gitignore') -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath (Join-Path $stageDir 'assets/img/.gitignore') -Force -ErrorAction SilentlyContinue

$url = if ($Root) { "http://127.0.0.1:$Port/" } else { "http://127.0.0.1:$Port/AgentHub/" }
Write-Host "[3/3] 站点已就绪：$url" -ForegroundColor Green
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