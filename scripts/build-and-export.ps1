param(
    [string]$ImageName = "nas-media-manager",
    [string]$Tag = "latest",
    [ValidateSet("linux/amd64", "linux/arm64")]
    [string]$Platform = "linux/amd64",
    [string]$OutputDir = "dist"
)

$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
Push-Location $RootDir
try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Error "未检测到 docker 命令。请先安装 Docker Desktop，或直接将本仓库推送到 GitHub 由 GitHub Actions 自动构建镜像。"
        exit 1
    }

    $ArchSuffix = ($Platform -split "/")[1]
    $FullTag = "${ImageName}:${Tag}"
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
    $TarFile = Join-Path $OutputDir "${ImageName}-${Tag}-${ArchSuffix}.tar"

    Write-Host "[1/2] 正在为平台 $Platform 构建镜像 $FullTag ..." -ForegroundColor Cyan
    docker build --platform $Platform -t $FullTag .

    Write-Host "[2/2] 正在导出镜像包到 $TarFile ..." -ForegroundColor Cyan
    docker save -o $TarFile $FullTag

    Write-Host "`n完成！已生成镜像包: $TarFile" -ForegroundColor Green
    Write-Host "下一步：将 .tar 文件上传到极空间，在 极空间 Docker -> 镜像 -> 导入 中加载即可配合 docker-compose.yml 启动。" -ForegroundColor Yellow
}
finally {
    Pop-Location
}
