# Creates the desktop shortcut: starts Steam Card ROI Monitor, or offers to stop it if running.
# Run once from the project folder: powershell -ExecutionPolicy Bypass -File create_shortcuts.ps1
$root = $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$launcher = Join-Path $root "launcher.pyw"
if (-not (Test-Path $pythonw)) { throw "Нет $pythonw — сначала создай .venv и установи зависимости (README)." }
$desktop = [Environment]::GetFolderPath("Desktop")
$shell = New-Object -ComObject WScript.Shell
# The separate stop shortcut of the first version is no longer needed
Remove-Item (Join-Path $desktop "Остановить Steam ROI Monitor.lnk") -ErrorAction SilentlyContinue
foreach ($s in @(
    @{ Name = "Steam ROI Monitor"; Args = "`"$launcher`""; Icon = "$env:SystemRoot\System32\imageres.dll,1" }
)) {
    $lnk = $shell.CreateShortcut((Join-Path $desktop "$($s.Name).lnk"))
    $lnk.TargetPath = $pythonw
    $lnk.Arguments = $s.Args
    $lnk.WorkingDirectory = $root
    $lnk.IconLocation = $s.Icon
    $lnk.Description = "Steam Card ROI Monitor"
    $lnk.Save()
    "Создан ярлык: $($s.Name)"
}
