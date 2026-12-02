<#
AgentHub computer-use probe window (harmless, local, no network).

Creates one WinForms window titled "AgentHub CU Probe [<token>]" with a text box
and a Confirm button.  Every keystroke and every click is written to
state.json; a confirmed click writes result.json.

This is the only window the harness is allowed to drive.
#>
param(
    [Parameter(Mandatory = $true)][string]$Out,
    [Parameter(Mandatory = $true)][string]$Token,
    [int]$Seconds = 70,
    [string]$ReadyFile = ""
)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

New-Item -ItemType Directory -Force -Path $Out | Out-Null
$script:presses = 0
$script:keyEvents = New-Object System.Collections.ArrayList
$script:statePath = Join-Path $Out 'state.json'
$script:resultPath = Join-Path $Out 'result.json'

$form = New-Object System.Windows.Forms.Form
$form.Text = "AgentHub CU Probe [$Token]"
$form.Size = New-Object System.Drawing.Size(460, 230)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false

$title = New-Object System.Windows.Forms.Label
$title.Text = 'AgentHub computer-use probe'
$title.Font = New-Object System.Drawing.Font('Segoe UI', 11, [System.Drawing.FontStyle]::Bold)
$title.AutoSize = $true
$title.Location = New-Object System.Drawing.Point(24, 18)
$form.Controls.Add($title)

$subtitle = New-Object System.Windows.Forms.Label
$subtitle.Text = "Token: $Token"
$subtitle.AutoSize = $true
$subtitle.Location = New-Object System.Drawing.Point(24, 46)
$form.Controls.Add($subtitle)

$textBox = New-Object System.Windows.Forms.TextBox
$textBox.Name = 'ProbeInput'
$textBox.Location = New-Object System.Drawing.Point(26, 78)
$textBox.Size = New-Object System.Drawing.Size(390, 26)
$form.Controls.Add($textBox)

$button = New-Object System.Windows.Forms.Button
$button.Name = 'ProbeConfirm'
$button.Text = 'Confirm'
$button.Location = New-Object System.Drawing.Point(26, 118)
$button.Size = New-Object System.Drawing.Size(120, 32)
$form.Controls.Add($button)
$form.AcceptButton = $button

$status = New-Object System.Windows.Forms.Label
$status.Text = 'waiting'
$status.AutoSize = $true
$status.ForeColor = [System.Drawing.Color]::DarkGreen
$status.Location = New-Object System.Drawing.Point(160, 128)
$form.Controls.Add($status)

function Write-ProbeState {
    $payload = [ordered]@{
        schema     = 'agenthub.cu-probe/1'
        token      = $Token
        title      = $form.Text
        typed      = $textBox.Text
        presses    = $script:presses
        key_events = @($script:keyEvents | Select-Object -Last 40)
        updated_at = (Get-Date).ToUniversalTime().ToString('o')
        confirmed  = ($script:presses -gt 0)
    }
    ($payload | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $script:statePath -Encoding utf8
}

function Write-ProbeResult {
    $payload = [ordered]@{
        schema   = 'agenthub.cu-probe-result/1'
        token    = $Token
        typed    = $textBox.Text
        presses  = $script:presses
        at       = (Get-Date).ToUniversalTime().ToString('o')
    }
    ($payload | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $script:resultPath -Encoding utf8
}

$textBox.Add_TextChanged({ Write-ProbeState })
$textBox.Add_KeyDown({
    param($sender, $eventArgs)
    [void]$script:keyEvents.Add($eventArgs.KeyCode.ToString())
    if ($script:keyEvents.Count -gt 200) { $script:keyEvents.RemoveAt(0) }
})
$button.Add_Click({
    $script:presses++
    $status.Text = "confirmed x$($script:presses)"
    Write-ProbeState
    Write-ProbeResult
})
$form.Add_Shown({ $textBox.Focus() })
$form.Add_FormClosing({ Write-ProbeState })

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = $Seconds * 1000
$timer.Add_Tick({ $timer.Stop(); $form.Close() })
$timer.Start()

Write-ProbeState
if ($ReadyFile) {
    (@{ pid = $PID } | ConvertTo-Json) | Set-Content -LiteralPath $ReadyFile -Encoding utf8
}

[void]$form.ShowDialog()
