# Verification-reference only. Select a real existing folder in the already
# identified native Shell tree. Never return a path to or alter the product.
param(
    [Parameter(Mandatory=$true)][Int64]$Window,
    [Parameter(Mandatory=$true)][Int32]$HelperPid,
    [Parameter(Mandatory=$true)][string]$Destination
)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
    $env:GITHUB_REF -cne 'refs/heads/verify/awqm-service-manager-backup' -or
    $env:GITHUB_JOB -cne 'service-manager-verify' -or $Destination -cnotmatch '^[A-Za-z]:\\AWQM-BC-External-[0-9a-f]{24}$' -or
    !(Test-Path -LiteralPath $Destination -PathType Container)) {
    throw 'Exact disposable backup fixture unavailable'
}
$observed = @{
    drive_found=$false; leaf_found=$false; leaf_selected=$false; tree_observed=$false
    stage='assembly'; error_kind='none'; item_count=0; namespace_count=0
    expandable_namespace_count=0; drive_node_count=0; leaf_node_count=0
}
try {
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    $observed.stage='window'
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
        # AutomationElementCollection is an indexed .NET collection, not an
        # exposed Item() method on every Windows PowerShell runtime.
        return $trees[0]
    }
    function Read-Items($container) {
        $rows = $container.FindAll($scope,$itemCondition)
        if ($rows.Count -gt 1024) { throw 'Native tree unexpectedly large' }
        for ($i=0; $i -lt $rows.Count; $i++) { $rows[$i] }
    }
    function Expand-Exact($item) {
        if ($item.Current.ProcessId -ne $HelperPid) { throw 'Native tree item owner changed' }
        $value=$null
        if (!$item.TryGetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern,[ref]$value) -or $null -eq $value) {
            return $false
        }
        $pattern=[Windows.Automation.ExpandCollapsePattern]$value
        if ($pattern.Current.ExpandCollapseState -eq [Windows.Automation.ExpandCollapseState]::Collapsed) {
            $pattern.Expand()
        }
        return $true
    }
    $drive = $Destination.Substring(0,2)
    $leaf = Split-Path -Leaf $Destination
    $observed.stage='tree'
    $tree=Read-Tree
    $observed.tree_observed=$true
    # Only expand the known Desktop/This PC namespace nodes and exact drive.
    # Never traverse unrelated folders or select a fuzzy matching leaf.
    for ($i=0; $i -lt 25; $i++) {
        $observed.stage='enumerate-items'
        $items = @(Read-Items (Read-Tree))
        $observed.item_count=$items.Count
        $observed.stage='find-drive'
        $drives = @($items | Where-Object {
            $name=[string]$_.Current.Name
            $name -ceq $drive -or $name.EndsWith(" ($drive)",[StringComparison]::OrdinalIgnoreCase)
        })
        $observed.drive_node_count=$drives.Count
        if ($drives.Count -gt 1) { throw 'Ambiguous native drive node' }
        if ($drives.Count -eq 1) {
            $observed.drive_found=$true
            $observed.stage='expand-drive'
            if (!(Expand-Exact $drives[0])) { throw 'Exact drive expansion pattern unavailable' }
            Start-Sleep -Milliseconds 250
            $observed.stage='find-leaf'
            $children = @(Read-Items $drives[0])
            $matching=@($children | Where-Object { ([string]$_.Current.Name) -ceq $leaf })
            $observed.leaf_node_count=$matching.Count
            if ($matching.Count -gt 1) { throw 'Ambiguous synthetic destination node' }
            if ($matching.Count -eq 1) {
                $observed.leaf_found=$true
                $observed.stage='select-leaf'
                if ($matching[0].Current.ProcessId -ne $HelperPid) { throw 'Destination node owner changed' }
                $value=$null
                if (!$matching[0].TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern,[ref]$value) -or
                    $null -eq $value) { throw 'Exact destination selection pattern unavailable' }
                $select=[Windows.Automation.SelectionItemPattern]$value
                $select.Select()
                if (!$select.Current.IsSelected) { throw 'Exact synthetic folder not selected' }
                $observed.leaf_selected=$true
                break
            }
        } else {
            $observed.stage='expand-namespaces'
            $parents = @($items | Where-Object {
                ([string]$_.Current.Name) -in @('Desktop','This PC','Computer','My Computer') })
            $observed.namespace_count=$parents.Count
            $observed.expandable_namespace_count=0
            foreach ($parent in $parents) {
                if (Expand-Exact $parent) {$observed.expandable_namespace_count++}
            }
        }
        Start-Sleep -Milliseconds 400
    }
    if (!$observed.leaf_selected) { throw 'Exact native destination selection unavailable' }
    $observed.stage='complete'
    $observed | ConvertTo-Json -Compress
} catch {
    # No window contents, file names, identifiers, private paths or exception
    # messages in logs. Fixed stage/class categories distinguish API failure
    # from unavailable namespace and item provider.
    $e=$_.Exception
    $errorKinds=@('MethodInvocationException','RuntimeException','InvalidOperationException',
        'ElementNotAvailableException','NotSupportedException','ArgumentException','COMException',
        'PropertyNotFoundException','MethodNotFoundException')
    $kind=$e.GetType().Name
    if ($kind -in $errorKinds) {$observed.error_kind=$kind} else {$observed.error_kind='other'}
    $observed | ConvertTo-Json -Compress
    throw 'Native synthetic destination tree selection did not complete'
}
