# Windows PowerShell 5.1 / PowerShell 7
# .\install.ps1 -InstallDir "$HOME\Talktrace" -SkipModel -NoLaunch
# Run in a child scope so irm | iex leaves the caller's preferences alone.
[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()][string]$InstallDir = (Join-Path $env:USERPROFILE 'Talktrace'),
    [switch]$SkipModel,
    [switch]$NoLaunch
)

& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'

    # Keep UTF-8 without a BOM for Invoke-Expression. PowerShell 5.1 may read
    # a local file as ANSI or a response without charset as ISO-8859-1.
    $messages = @'
start=启动言迹.bat
system=请在 Windows 10/11 x64 系统上运行此脚本。
path=请用 -InstallDir 指定本机的新文件夹或空文件夹。
occupied=安装目录已存在文件或是链接，已停止以免覆盖数据。请指定新目录，或双击原目录中的「启动言迹.bat」。
version=正在从官网获取言迹 Windows 版发布信息…
invalid=无法确认官网发布信息或下载地址，已停止安装。
download=正在下载言迹 Windows 版 v{0} 并核对文件，约 74 MiB…
corrupt=校验失败，文件可能不完整或已被更改。
extract=校验通过，正在解压应用…
missing=安装包缺少必要文件，已停止启动。
model=正在从 {0} 下载 X-ASR 960ms 语音模型并校验，约 128 MB…
mirror=主站加速源
official=GitHub 官方源
failed={0} 未能完成模型下载或校验。
ready=语音模型已安装，四个模型文件均已通过校验。
manual=首次转写前，请在「离线能力 → 一键下载」安装约 128 MB 的语音模型。
done=言迹已安装至 {0}
launch=正在打开言迹，请保留启动窗口。浏览器未自动打开时，请使用启动窗口显示的地址。
address=本机访问地址为 http://127.0.0.1:{0}/
later=准备好后，请双击安装目录中的「启动言迹.bat」。

'@
    if ($messages.StartsWith("start=$([char]0xE5)") -and $messages.Contains([char]0x8A)) {
        $messages = [Text.Encoding]::UTF8.GetString([Text.Encoding]::GetEncoding(28591).GetBytes($messages))
    } elseif (-not $messages.StartsWith("start=$([char]0x542F)") -and $PSCommandPath) {
        $messages = ([IO.File]::ReadAllLines($PSCommandPath) -cmatch '^[a-z]+=') -join [Environment]::NewLine
    }
    $msg = ConvertFrom-StringData -StringData $messages

    function Assert-EmptyDestination {
        if (Test-Path -LiteralPath $InstallDir) {
            $dir = Get-Item -LiteralPath $InstallDir -Force
            if (-not $dir.PSIsContainer -or ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                (Get-ChildItem -LiteralPath $InstallDir -Force | Select-Object -First 1)) {
                throw $msg.occupied
            }
        }
    }

    function Assert-FileHash($File, $Expected) {
        if ((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $Expected) {
            throw $msg.corrupt
        }
    }

    function Install-Application {
        Write-Host $msg.version
        $release = Invoke-RestMethod -Uri 'https://talktrace.codexai.club/releases/latest.json' -UseBasicParsing -TimeoutSec 30
        $version = '1.2.1'
        $expectedBytes = 77580578
        $expected = 'ecaa719e8057298547bc0d527f8004b1810f7b42e9ef199696302138ba4f3f8a'
        $windows = @($release.platforms | Where-Object { $_.id -eq 'windows-x64' -and $_.availability -eq 'public' })
        $name = "talktrace-web-v$version-win-x64.zip"
        $url = "https://github.com/luguochang/meeting-copilot/releases/download/v$version/$name"
        if ($release.status -cne 'public' -or $release.version -cne $version -or
            $windows.Count -ne 1 -or $windows[0].url -cne $url -or $windows[0].sha256Url -cne "$url.sha256" -or
            $windows[0].sha256 -ne $expected -or $windows[0].sizeBytes -ne $expectedBytes) {
            throw $msg.invalid
        }

        Write-Host ($msg.download -f $version)
        $checksum = Invoke-RestMethod -Uri $windows[0].sha256Url -UseBasicParsing -TimeoutSec 30
        if ([string]$checksum -notmatch '\A([a-fA-F0-9]{64})\s+\*?(\S+)\s*\z' -or $Matches[2] -cne $name) {
            throw $msg.invalid
        }
        if ($Matches[1] -ne $expected) {
            throw $msg.corrupt
        }

        $zip = [IO.Path]::GetTempFileName()
        try {
            Invoke-WebRequest -Uri $windows[0].url -UseBasicParsing -TimeoutSec 600 -OutFile $zip
            if ((Get-Item -LiteralPath $zip).Length -ne $expectedBytes) { throw $msg.corrupt }
            Assert-FileHash $zip $expected
            Write-Host $msg.extract
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            Assert-EmptyDestination
            [IO.Compression.ZipFile]::ExtractToDirectory($zip, $InstallDir, [Text.Encoding]::UTF8)
        } finally {
            [IO.File]::Delete($zip)
        }
        foreach ($item in $msg.start, 'app\launcher.py', 'app\backend.zip', 'app\frontend\index.html',
                 'runtime\backend\python.exe', 'runtime\sherpa\python.exe') {
            if (-not [IO.File]::Exists((Join-Path $InstallDir $item))) { throw $msg.missing }
        }
    }

    function Install-VoiceModel {
        $tar = Join-Path $env:SystemRoot 'System32\tar.exe'
        if (-not [IO.File]::Exists($tar)) { return $false }

        $folder = 'sherpa-onnx-x-asr-960ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05'
        $sources = [ordered]@{
            mirror = "https://talktrace.codexai.club/models/$folder.tar.bz2"
            official = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$folder.tar.bz2"
        }
        # Pin the archive before extraction and the four runtime files before publication.
        $pins = @{
            'decoder.onnx' = 'a1cbc9eac2d5e3fb6617a218c67ad6daaa7f4e0fd225f08b2c22ab0413c8c257'
            'encoder.int8.onnx' = '017e3cf23097302dbc57ebd72cf4a209cf55c367920669e2d9ce9c0381a96ddd'
            'joiner.int8.onnx' = 'aedb7fa697b2ab43f20499826fff7c997eea7d67db77be97769aeeeb726e63b3'
            'tokens.txt' = 'b818a60878b9aae978cbb8ad594acbd403d76d1af2e31ef4197c84e2dbdba27c'
        }
        $members = @($pins.Keys | ForEach-Object { "$folder/$_" })
        $models = Join-Path $InstallDir 'models'
        [void][IO.Directory]::CreateDirectory($models)
        foreach ($source in $sources.Keys) {
            $stage = Join-Path $models ([IO.Path]::GetRandomFileName())
            $archive = [IO.Path]::GetTempFileName()
            try {
                Write-Host ($msg.model -f $msg[$source])
                Invoke-WebRequest -Uri $sources[$source] -UseBasicParsing -TimeoutSec 600 -OutFile $archive
                Assert-FileHash $archive '0a92b798bd6801c333c7ce8aebf5ba769bfe7f3f3511699a67837b2288428603'
                [void][IO.Directory]::CreateDirectory($stage)
                & $tar -xf $archive -C $stage --strip-components 1 @members
                if ($LASTEXITCODE -ne 0) { throw $msg.corrupt }
                foreach ($file in $pins.Keys) {
                    Assert-FileHash (Join-Path $stage $file) $pins[$file]
                }
                [IO.Directory]::Move($stage, (Join-Path $models 'sherpa-xasr-960'))
                return $true
            } catch {
                Write-Warning ($msg.failed -f $msg[$source])
            } finally {
                [IO.File]::Delete($archive)
                if ([IO.Directory]::Exists($stage)) {
                    foreach ($file in $pins.Keys) { [IO.File]::Delete((Join-Path $stage $file)) }
                    [IO.Directory]::Delete($stage)
                }
            }
        }
        return $false
    }

    if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) { throw $msg.system }
    $InstallDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($InstallDir)
    if ($InstallDir -notmatch '^[a-zA-Z]:\\') { throw $msg.path }
    Assert-EmptyDestination

    $protocol = [Net.ServicePointManager]::SecurityProtocol
    try {
        [Net.ServicePointManager]::SecurityProtocol = $protocol -bor [Net.SecurityProtocolType]::Tls12
        Install-Application
        if (-not $SkipModel -and (Install-VoiceModel)) {
            Write-Host $msg.ready
        } else {
            Write-Host $msg.manual
        }
    } finally {
        [Net.ServicePointManager]::SecurityProtocol = $protocol
    }

    Write-Host ($msg.done -f $InstallDir)
    if ($NoLaunch) {
        Write-Host $msg.later
        return
    }
    Write-Host $msg.launch
    $process = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\cmd.exe') -WorkingDirectory $InstallDir -ArgumentList ("/d /c .\" + $msg.start) -PassThru
    $record = Join-Path $InstallDir 'data\launcher.pid'
    for ($i = 0; $i -lt 50 -and -not $process.HasExited; $i++) {
        Start-Sleep -Milliseconds 200
        if ([IO.File]::Exists($record)) {
            try {
                $port = [int]([IO.File]::ReadAllText($record) | ConvertFrom-Json).port
                if ($port -gt 0 -and $port -le 65535) {
                    Write-Host ($msg.address -f $port)
                    break
                }
            } catch { continue }
        }
    }
}
