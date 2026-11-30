# 서버 PC: 바탕화면 아이콘 + 로그인하면 웹앱 자동으로 켜기.
#
#   Git Bash에서 (저장소 폴더):  powershell -ExecutionPolicy Bypass -File scripts/windows/setup_shortcuts.ps1
#   되돌리기:                   powershell -ExecutionPolicy Bypass -File scripts/windows/setup_shortcuts.ps1 -Remove
#
# 만드는 것
#   바탕화면  '지일 입찰 공고'           — 최신 코드 받기 + 웹앱 다시 켜기(예전에 Git Bash에 치던 한 줄) + 브라우저로 열기
#   바탕화면  '지일 입찰 공고 (팀원용)'   — 사내 주소로 여는 아이콘. 팀원에게 이 파일을 보내 각자 바탕화면에 둠
#   시작프로그램 '지일 웹앱 서버'         — Windows에 로그인하면 웹앱을 최소화한 창으로 켬
# .env(PORT·APP_TOKEN)는 읽기만 한다. 토큰은 아이콘 파일에만 들어가고 저장소엔 안 올라감.

param([switch]$Remove)
$ErrorActionPreference = 'Stop'

$repo    = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$desktop = [Environment]::GetFolderPath('Desktop')
$startup = [Environment]::GetFolderPath('Startup')
$siteLnk   = Join-Path $desktop '지일 입찰 공고.lnk'
$oldSite   = Join-Path $desktop '지일 입찰 공고.url'
$teamUrl   = Join-Path $desktop '지일 입찰 공고 (팀원용).url'
$oldUpdate = Join-Path $desktop '지일 웹앱 업데이트.lnk'
$autoLnk   = Join-Path $startup '지일 웹앱 서버.lnk'

if ($Remove) {
    foreach ($f in @($siteLnk, $oldSite, $teamUrl, $oldUpdate, $autoLnk)) {
        if (Test-Path $f) { Remove-Item $f; Write-Host "지움: $f" }
    }
    Write-Host '자동 실행과 바탕화면 아이콘을 지웠습니다.'
    exit 0
}

# ── .env 읽기 ───────────────────────────────────────────
$envFile = Join-Path $repo '.env'
if (-not (Test-Path $envFile)) {
    Write-Host '!! .env가 없습니다 — 먼저 Git Bash에서 bash webapp/start.sh 를 한 번 실행해 인증키를 넣으세요.'
    exit 1
}
$conf = @{}
foreach ($line in Get-Content $envFile -Encoding UTF8) {
    if ($line -match '^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$') {
        $v = $Matches[2]
        if ($v.Length -ge 2 -and (($v[0] -eq "'" -and $v[-1] -eq "'") -or ($v[0] -eq '"' -and $v[-1] -eq '"'))) {
            $v = $v.Substring(1, $v.Length - 2)
        }
        $conf[$Matches[1]] = $v
    }
}
$port  = if ($conf['PORT']) { $conf['PORT'] } else { '8765' }
$token = $conf['APP_TOKEN']
if (-not $token) {
    Write-Host '!! .env에 APP_TOKEN이 없습니다 — 먼저 bash webapp/start.sh 를 한 번 실행하세요(토큰을 만들어 저장함).'
    exit 1
}

# ── Git Bash 찾기 ───────────────────────────────────────
$gitBash = $null
$git = Get-Command git.exe -ErrorAction SilentlyContinue
if ($git) {
    $cand = Join-Path (Split-Path (Split-Path $git.Source)) 'git-bash.exe'
    if (Test-Path $cand) { $gitBash = $cand }
}
if (-not $gitBash) {
    foreach ($cand in @("$env:ProgramFiles\Git\git-bash.exe", "${env:ProgramFiles(x86)}\Git\git-bash.exe", "$env:LOCALAPPDATA\Programs\Git\git-bash.exe")) {
        if ($cand -and (Test-Path $cand)) { $gitBash = $cand; break }
    }
}
if (-not $gitBash) {
    Write-Host '!! Git Bash(git-bash.exe)를 찾지 못했습니다.'
    exit 1
}

# ── 이 PC의 사내 주소 ───────────────────────────────────
$lanIp = $null
try {
    $udp = New-Object System.Net.Sockets.UdpClient
    $udp.Connect('192.168.0.1', 80)
    $lanIp = $udp.Client.LocalEndPoint.Address.ToString()
    $udp.Close()
} catch { }
if (-not $lanIp -or $lanIp -like '127.*' -or $lanIp -like '169.254.*' -or $lanIp -eq '0.0.0.0') {
    $lanIp = $null
    try {
        $route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction Stop | Sort-Object RouteMetric | Select-Object -First 1
        $lanIp = (Get-NetIPAddress -InterfaceIndex $route.InterfaceIndex -AddressFamily IPv4 -ErrorAction Stop |
                  Where-Object { $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1).IPAddress
    } catch { }
}
if (-not $lanIp) {
    try {
        $lanIp = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
                  Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
                  Select-Object -First 1).IPAddress
    } catch { }
}

$icon = Join-Path $PSScriptRoot 'jiil.ico'
$ansi = [System.Text.Encoding]::Default   # .url 파일은 Windows 기본 인코딩으로 읽힘

function Write-UrlFile($path, $url, $iconFile) {
    $text = "[InternetShortcut]`r`nURL=$url`r`n"
    if ($iconFile) { $text += "IconFile=$iconFile`r`nIconIndex=0`r`n" }
    [System.IO.File]::WriteAllText($path, $text, $ansi)
    Write-Host "만듦: $path"
}

$shell = New-Object -ComObject WScript.Shell
function Write-Lnk($path, $arguments, $minimized) {
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $gitBash
    $s.Arguments = $arguments
    $s.WorkingDirectory = $repo
    $s.IconLocation = "$icon,0"
    if ($minimized) { $s.WindowStyle = 7 }
    $s.Save()
    Write-Host "만듦: $path"
}

foreach ($f in @($oldSite, $oldUpdate)) { if (Test-Path $f) { Remove-Item $f } }   # 예전 판 아이콘
Write-Lnk $siteLnk "--cd=`"$repo`" -c `"bash scripts/windows/update_and_start.sh --open`"" $false
# 팀원 PC엔 이 저장소가 없음 — Windows는 인터넷 주소(http)의 아이콘 그림을 안 읽어서, 팀원도 열 수 있는
# NAS 공유 폴더의 저장소 사본(NAS가 main을 받아 둠) 그림을 씀. 위치는 .env TEAM_ICON, 없으면 DOC_STATES_FILE
# (NAS 저장소/data/…)에서 저장소 자리를 알아냄. 못 찾으면 그림 없이(브라우저 그림).
$teamIcon = $conf['TEAM_ICON']
if (-not $teamIcon -and $conf['DOC_STATES_FILE']) {
    $nasRepo = ($conf['DOC_STATES_FILE'] -replace '/', '\') -replace '\\data\\[^\\]*$', ''
    if ($nasRepo -like '\\*') { $teamIcon = Join-Path $nasRepo 'webapp\static\icons\jiil.ico' }
}
if ($teamIcon) { $teamIcon = $teamIcon -replace '/', '\' }
if ($teamIcon -and -not (Test-Path $teamIcon)) {
    Write-Host "!! 팀원용 아이콘 그림을 찾지 못함: $teamIcon"
    $teamIcon = $null
}
if ($lanIp) { Write-UrlFile $teamUrl "http://${lanIp}:$port/?t=$token" $teamIcon }
else { Write-Host '!! 이 PC의 사내 주소를 찾지 못해 팀원용 아이콘은 만들지 않았습니다.' }
Write-Lnk $autoLnk   "--cd=`"$repo`" -c `"bash webapp/start.sh`"" $true

Write-Host ''
Write-Host '끝났습니다.'
Write-Host ' - 다음에 Windows에 로그인하면 웹앱이 최소화한 창으로 저절로 켜집니다(그 창은 닫지 마세요).'
Write-Host ' - 바탕화면 ''지일 입찰 공고''를 누르면 최신 코드를 받아 웹앱을 다시 켜고 브라우저로 엽니다.'
if ($lanIp) { Write-Host " - 팀원용 아이콘 주소: http://${lanIp}:$port/  (파일을 팀원에게 보내 바탕화면에 두면 됨)" }
