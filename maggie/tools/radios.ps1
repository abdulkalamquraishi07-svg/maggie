# Read or set the Bluetooth / Wi-Fi radio. Usage: radios.ps1 -Kind Bluetooth|WiFi [-State On|Off]
# Uses the Windows.Devices.Radios API (needs Windows PowerShell 5.1, which ships with Windows).
param([Parameter(Mandatory)][ValidateSet('Bluetooth', 'WiFi')][string]$Kind,
      [ValidateSet('', 'On', 'Off')][string]$State = '')
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result }
[Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType = WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioAccessStatus, Windows.System.Devices, ContentType = WindowsRuntime] | Out-Null
[Windows.Devices.Radios.RadioState, Windows.System.Devices, ContentType = WindowsRuntime] | Out-Null
Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$radio = $radios | Where-Object { $_.Kind -eq $Kind } | Select-Object -First 1
if (-not $radio) { Write-Output 'NONE'; exit }
if ($State) {
    $r = Await ($radio.SetStateAsync([Windows.Devices.Radios.RadioState]::$State)) ([Windows.Devices.Radios.RadioAccessStatus])
    if ("$r" -ne 'Allowed') { Write-Output "DENIED $r"; exit }
}
Write-Output $radio.State
