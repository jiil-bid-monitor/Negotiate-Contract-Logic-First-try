# 서버 PC: 디자인 평가서 제작 웹앱 바탕화면 아이콘.
#
#   Git Bash에서 (저장소 폴더):  powershell -ExecutionPolicy Bypass -File scripts/windows/setup_proposal_shortcut.ps1
#   되돌리기:                   powershell -ExecutionPolicy Bypass -File scripts/windows/setup_proposal_shortcut.ps1 -Remove
#
# 만드는 것
#   바탕화면  '지일 디자인 평가서'                 — 최신 코드 받기 + 웹앱(8770) 다시 켜기 + 브라우저로 열기 (proposal/update_and_start.sh --open)
#   바탕화면  '지일 디자인 평가서 (팀원용)'         — 사내 주소로 여는 아이콘(이 PC용)
#   바탕화면  '지일 디자인 평가서 (팀원용 설치).cmd' — 팀원에게 보내는 파일. 두 번 누르면 그 PC 바탕화면에 아이콘을 만듦
# .env(PROPOSAL_PORT·APP_TOKEN)는 읽기만 한다. 토큰은 아이콘 파일에만 들어가고 저장소엔 안 올라감.
# 수집 웹앱 아이콘(setup_shortcuts.ps1)과 따로 — 그림도 다름(proposal.ico).

param([switch]$Remove)
$ErrorActionPreference = 'Stop'

$repo    = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$desktop = [Environment]::GetFolderPath('Desktop')
$name    = '지일 디자인 평가서'
$siteLnk = Join-Path $desktop "$name.lnk"
$teamUrl = Join-Path $desktop "$name (팀원용).url"
$teamCmd = Join-Path $desktop "$name (팀원용 설치).cmd"

if ($Remove) {
    foreach ($f in @($siteLnk, $teamUrl, $teamCmd)) {
        if (Test-Path $f) { Remove-Item $f; Write-Host "지움: $f" }
    }
    Write-Host '디자인 평가서 바탕화면 아이콘을 지웠습니다.'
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
$port  = if ($conf['PROPOSAL_PORT']) { $conf['PROPOSAL_PORT'] } else { '8770' }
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

$icon = Join-Path $PSScriptRoot 'proposal.ico'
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

if (-not (Test-Path (Join-Path $repo 'proposal\web.py'))) {
    Write-Host '!! 이 폴더에 디자인 평가서 웹앱이 없습니다 — 웹앱이 있는 브랜치(또는 병합된 main)를 받은 뒤 다시 실행하세요.'
    exit 1
}
Write-Lnk $siteLnk "--cd=`"$repo`" -c `"bash proposal/update_and_start.sh --open`"" $false
if ($lanIp) {
    $teamLink = "http://${lanIp}:$port/?t=$token"
    Write-UrlFile $teamUrl $teamLink $icon
    $b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($icon))
    $ps = @"
`$dir = Join-Path `$env:LOCALAPPDATA 'JiilBid'
New-Item -ItemType Directory -Force -Path `$dir | Out-Null
`$ico = Join-Path `$dir 'proposal.ico'
[IO.File]::WriteAllBytes(`$ico, [Convert]::FromBase64String('$b64'))
`$desk = [Environment]::GetFolderPath('Desktop')
`$link = Join-Path `$desk '$name.lnk'
`$s = (New-Object -ComObject WScript.Shell).CreateShortcut(`$link)
`$s.TargetPath = Join-Path `$env:SystemRoot 'System32\rundll32.exe'
`$s.Arguments = 'url.dll,FileProtocolHandler $teamLink'
`$s.IconLocation = "`$ico,0"
`$s.Save()
try { ie4uinit.exe -show } catch { }
Write-Host '만듦: ' `$link
Start-Sleep -Seconds 3
"@
    $cmd = "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -Command `"`$t=[IO.File]::ReadAllText('%~f0',[Text.Encoding]::UTF8); iex `$t.Substring(`$t.LastIndexOf('#PS#')+4)`"`r`nexit /b`r`n#PS#`r`n" + ($ps -replace "`r?`n", "`r`n")
    [IO.File]::WriteAllText($teamCmd, $cmd, (New-Object System.Text.UTF8Encoding $false))
    Write-Host "만듦: $teamCmd"
}
else { Write-Host '!! 이 PC의 사내 주소를 찾지 못해 팀원용 아이콘은 만들지 않았습니다.' }

Write-Host ''
Write-Host '끝났습니다.'
Write-Host " - 바탕화면 '$name'을 누르면 최신 코드를 받아 디자인 평가서 웹앱을 다시 켜고 브라우저로 엽니다."
if ($lanIp) { Write-Host " - 팀원에게는 '$name (팀원용 설치).cmd'를 보내 두 번 누르게 하면 됨 (주소 http://${lanIp}:$port/)" }
