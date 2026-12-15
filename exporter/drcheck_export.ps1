# Dr. Check exporter (beta) - reads an Aspen Plus .apw or .bkp file through Aspen Plus's own
# automation interface and saves every stream and block result to <name>.drcheck.json.
# Needs Aspen Plus installed on this computer. Nothing is sent anywhere.
param([Parameter(Mandatory = $true)][string]$SimFile)

$ErrorActionPreference = "Stop"
$SimFile = (Resolve-Path $SimFile).Path
$OutFile = [System.IO.Path]::ChangeExtension($SimFile, ".drcheck.json")
Write-Host "Dr. Check exporter: opening $SimFile with Aspen Plus (this can take a minute)..."

function Clean($v) {
    # Aspen returns COM variants; keep plain numbers, text and true/false, turn anything else into text.
    if ($null -eq $v -or $v -is [System.DBNull]) { return $null }
    if ($v -is [string] -or $v -is [bool] -or $v -is [double] -or $v -is [single] -or $v -is [decimal] -or
        $v -is [int] -or $v -is [long] -or $v -is [int16] -or $v -is [byte]) { return $v }
    return [string]$v
}

function Get-Leaf($node) {
    $v = $null; $u = $null
    try { $v = Clean $node.Value } catch {}
    try { $u = Clean $node.UnitString } catch {}
    if ($null -eq $v) { return $null }
    return [ordered]@{ v = $v; u = $u }
}

function Walk($node, [string]$prefix, [int]$depth, $out) {
    # Record every value under $node (up to 5 levels), keyed by its path below the starting node.
    if ($depth -gt 5 -or $out.Count -gt 3000) { return }
    $children = $null
    try { $children = $node.Elements } catch {}
    $count = 0
    try { $count = $children.Count } catch {}
    if ($count -gt 0) {
        foreach ($c in $children) {
            $name = [string]$c.Name
            Walk $c ($(if ($prefix) { "$prefix\$name" } else { $name })) ($depth + 1) $out
        }
    } else {
        $leaf = Get-Leaf $node
        if ($null -ne $leaf -and $prefix) { $out[[string]$prefix] = $leaf }
    }
}

$aspen = $null
try {
    $aspen = New-Object -ComObject Apwn.Document
    try { $aspen.SuppressDialogs = 1 } catch {}
    $aspen.InitFromArchive2($SimFile)
    $aspen.Visible = 0
    $tree = $aspen.Tree

    $result = [ordered]@{
        tool = "drcheck_export"; version = 1
        file = [System.IO.Path]::GetFileName($SimFile)
        exported = (Get-Date).ToString("s")
        streams = [ordered]@{}; blocks = [ordered]@{}
        properties = [ordered]@{}; status = [ordered]@{}; units = [ordered]@{}
    }

    foreach ($s in $tree.FindNode("\Data\Streams").Elements) {
        $sname = [string]$s.Name
        $o = [ordered]@{}
        $outNode = $tree.FindNode("\Data\Streams\$sname\Output")
        if ($outNode) { Walk $outNode "" 0 $o }
        $result.streams[$sname] = [ordered]@{ output = $o }
    }

    foreach ($b in $tree.FindNode("\Data\Blocks").Elements) {
        $bname = [string]$b.Name
        $type = $null
        try { $type = Clean $b.AttributeValue(6) } catch {}
        $ports = [ordered]@{}
        $portsNode = $tree.FindNode("\Data\Blocks\$bname\Ports")
        if ($portsNode) {
            foreach ($p in $portsNode.Elements) {
                $names = @(); foreach ($st in $p.Elements) { $names += [string]$st.Name }
                $ports[[string]$p.Name] = $names
            }
        }
        $o = [ordered]@{}
        $outNode = $tree.FindNode("\Data\Blocks\$bname\Output")
        if ($outNode) { Walk $outNode "" 0 $o }
        $result.blocks[$bname] = [ordered]@{ type = $type; ports = $ports; output = $o }
    }

    foreach ($path in @("\Data\Properties\Specifications\Input", "\Data\Components\Specifications\Input")) {
        $n = $tree.FindNode($path); $o = [ordered]@{}
        if ($n) { Walk $n "" 0 $o }; $result.properties[$path] = $o
    }
    foreach ($path in @("\Data\Results Summary\Run-Status", "\Data\Results Summary\Convergence")) {
        $n = $tree.FindNode($path); $o = [ordered]@{}
        if ($n) { Walk $n "" 0 $o }; $result.status[$path] = $o
    }
    $n = $tree.FindNode("\Data\Setup\Global\Input"); $o = [ordered]@{}
    if ($n) { Walk $n "" 0 $o }; $result.units["global"] = $o

    $result | ConvertTo-Json -Depth 12 | Out-File -FilePath $OutFile -Encoding utf8
    Write-Host ""
    Write-Host "Done. Upload this file to Dr. Check:" -ForegroundColor Green
    Write-Host "  $OutFile"
}
catch {
    Write-Host ""
    Write-Host "The export failed. Please send this message to the Dr. Check team:" -ForegroundColor Red
    Write-Host $_.Exception.Message
    Write-Host $_.ScriptStackTrace
}
finally {
    if ($aspen) { try { $aspen.Close() } catch {}; try { $aspen.Quit() } catch {} }
}
