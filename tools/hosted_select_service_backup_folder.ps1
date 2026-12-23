# Verification-reference only. Select a real existing folder in the already
# identified native Shell tree. Never return a path to or alter the product.
param(
    [Parameter(Mandatory=$true)][Int64]$Window,
    [Parameter(Mandatory=$true)][Int32]$HelperPid,
    [Parameter(Mandatory=$true)][string]$Destination
)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
    $env:GITHUB_REF -cne 'refs/heads/verify/awqm-service-recovery-backup' -or
    $env:GITHUB_JOB -cne 'service-bc-verify' -or $Destination -cnotmatch '^[A-Za-z]:\\AWQM-BC-External-[0-9a-f]{24}$' -or
    !(Test-Path -LiteralPath $Destination -PathType Container)) {
    throw 'Exact disposable backup fixture unavailable'
}
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$windowElement = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Window)
if ($null -eq $windowElement -or $windowElement.Current.ProcessId -ne $HelperPid) {
    throw 'Exact native helper tree ancestry unavailable'
}
$treeCondition = [Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::Tree)
$itemCondition = [Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::TreeItem)
$scope = [Windows.Automation.TreeScope]::Descendants
function Read-Tree {
    if ($windowElement.Current.ProcessId -ne $HelperPid) { throw 'Folder window owner changed' }
    $trees = $windowElement.FindAll($scope,$treeCondition)
    if ($trees.Count -ne 1) { throw 'Expected one native folder tree' }
    return $trees.Item(0)
}
function Read-Items {
    $rows = (Read-Tree).FindAll($scope,$itemCondition)
    if ($rows.Count -gt 1024) { throw 'Native tree unexpectedly large' }
    for ($i=0; $i -lt $rows.Count; $i++) { $rows.Item($i) }
}
function Expand-Exact($item) {
    if ($item.Current.ProcessId -ne $HelperPid) { throw 'Native tree item owner changed' }
    $pattern = $item.GetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern)
    if ($pattern.Current.ExpandCollapseState -eq [Windows.Automation.ExpandCollapseState]::Collapsed) {
        $pattern.Expand()
    }
}
$drive = $Destination.Substring(0,2)
$leaf = Split-Path -Leaf $Destination
$observed = @{
    drive_found=$false; leaf_found=$false; leaf_selected=$false; tree_observed=$true
}
try {
    # Only expand the known Desktop/This PC namespace nodes and exact drive.
    # Never traverse unrelated folders or select a fuzzy matching leaf.
    for ($i=0; $i -lt 25; $i++) {
        $items = @(Read-Items)
        $drives = @($items | Where-Object { $_.Current.Name -ceq $drive -or
            $_.Current.Name.EndsWith(" ($drive)",[StringComparison]::OrdinalIgnoreCase) })
        if ($drives.Count -gt 1) { throw 'Ambiguous native drive node' }
        if ($drives.Count -eq 1) {
            $observed.drive_found=$true
            Expand-Exact $drives[0]
            Start-Sleep -Milliseconds 250
            $children = $drives[0].FindAll($scope,$itemCondition)
            $matching = @()
            for ($j=0; $j -lt $children.Count; $j++) {
                if ($children.Item($j).Current.Name -ceq $leaf) { $matching += $children.Item($j) }
            }
            if ($matching.Count -gt 1) { throw 'Ambiguous synthetic destination node' }
            if ($matching.Count -eq 1) {
                $observed.leaf_found=$true
                if ($matching[0].Current.ProcessId -ne $HelperPid) { throw 'Destination node owner changed' }
                $select = $matching[0].GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern)
                $select.Select()
                if (!$select.Current.IsSelected) { throw 'Exact synthetic folder not selected' }
                $observed.leaf_selected=$true
                break
            }
        } else {
            $parents = @($items | Where-Object {
                $_.Current.Name -in @('Desktop','This PC','Computer','My Computer') })
            foreach ($parent in $parents) {
                Expand-Exact $parent
            }
        }
        Start-Sleep -Milliseconds 400
    }
    if (!$observed.leaf_selected) { throw 'Exact native destination selection unavailable' }
    $observed | ConvertTo-Json -Compress
} catch {
    # No window contents, file names, identifiers, or private paths in logs.
    $observed | ConvertTo-Json -Compress
    throw 'Native synthetic destination tree selection did not complete'
}
