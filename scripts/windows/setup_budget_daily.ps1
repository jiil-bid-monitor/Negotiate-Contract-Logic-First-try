# 서버 PC: 예산안 매일 자동 수집을 Windows 작업 스케줄러에 등록(2026-12-04 사용자 결정 — 매일 오전 9시 30분, 알림 없음, 수집만).
#
#   Git Bash에서 (저장소 폴더):  powershell -ExecutionPolicy Bypass -File scripts/windows/setup_budget_daily.ps1
#   되돌리기:                   powershell -ExecutionPolicy Bypass -File scripts/windows/setup_budget_daily.ps1 -Remove
#   다른 시각·폴더:              … -Time 09:30 -To "C:\…\2027년도 예산안"
#
# 작업 이름 '지일 예산안 매일 수집' — 이 PC 사용자로, 로그인해 있을 때 돎. 그 시각에 PC가 꺼져 있었으면 켜진 뒤 한 번(놓친 실행).
# 실행: pyw scripts\budget_daily.py --to <폴더> (저장소 폴더에서). 기록은 <폴더>\_수집 작업\_매일수집_기록.txt.

param(
    [switch]$Remove,
    [string]$Time = '09:30',
    [string]$To = (Join-Path ([Environment]::GetFolderPath('Desktop')) '99_영업자료\1.예산서\2027년도 예산안')
)
$ErrorActionPreference = 'Stop'
$name = '지일 예산안 매일 수집'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

if ($Remove) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "지움: 작업 '$name'"
    } else { Write-Host "작업 '$name'이 없습니다." }
    exit 0
}

# 창 없는 실행 파일(pyw·pythonw)로 — py.exe면 수집하는 몇 시간 동안 빈 검은 창이 떠 있음(12/08 사용자 제보)
$py = Get-Command pyw.exe -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command pythonw.exe -ErrorAction SilentlyContinue }
if (-not $py) { Write-Host '!! pyw.exe·pythonw.exe를 찾지 못했습니다.'; exit 1 }
if (-not (Test-Path $To)) { Write-Host "!! 예산안 폴더가 없습니다: $To"; exit 1 }

$action   = New-ScheduledTaskAction -Execute $py.Source -Argument "scripts\budget_daily.py --to `"$To`"" -WorkingDirectory $repo
$trigger  = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 12) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Description '예산안 홈페이지·CLIK 자동 수집 (scripts/budget_daily.py)' -Force | Out-Null
Write-Host "등록함: 작업 '$name' — 매일 $Time"
Write-Host "  실행: $($py.Source) scripts\budget_daily.py --to `"$To`""
Write-Host "  기록: $To\_수집 작업\_매일수집_기록.txt"
