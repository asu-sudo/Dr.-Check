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

function Get-Prop($obj, [string]$prop) {
    # Aspen's Name and Value are COM properties with an optional argument, so in PowerShell they
    # must be called like functions: $node.Value() not $node.Value. Plain properties are read normally.
    $r = $null
    try { $r = $obj.$prop(); return $r } catch {}
    try { $r = $obj.$prop([Type]::Missing); return $r } catch {}
    try { $r = $obj.$prop } catch { return $null }
    if ($r -is [System.Management.Automation.PSMemberInfo]) { return $null }   # a description, not a value
    return $r
}

function Get-Leaf($node) {
    $v = Clean (Get-Prop $node "Value")
    $u = Clean (Get-Prop $node "UnitString")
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
            $name = [string](Get-Prop $c "Name")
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
    # .bkp files open with InitFromArchive2; .apw files with InitFromFile2. Try the matching one first.
    $ext = [System.IO.Path]::GetExtension($SimFile).ToLower()
    $openers = if ($ext -eq ".apw") { @("InitFromFile2", "InitFromArchive2") } else { @("InitFromArchive2", "InitFromFile2") }
    $opened = $false; $lastError = $null
    foreach ($m in $openers) {
        for ($try = 1; $try -le 2 -and -not $opened; $try++) {
            try { $aspen.$m($SimFile) | Out-Null; $opened = $true }
            catch { $lastError = $_.Exception.Message; Start-Sleep -Seconds 5 }
        }
        if ($opened) { break }
    }
    if (-not $opened) {
        throw "Aspen Plus could not open the file ($lastError). Close every Aspen Plus window, end any " +
              "'AspenPlus' or 'apmain' task in Task Manager, then try again."
    }
    try { $aspen.Visible = 0 } catch {}
    $tree = $aspen.Tree

    $result = [ordered]@{
        tool = "drcheck_export"; version = 1
        file = [System.IO.Path]::GetFileName($SimFile)
        exported = (Get-Date).ToString("s")
        streams = [ordered]@{}; blocks = [ordered]@{}
        properties = [ordered]@{}; status = [ordered]@{}; units = [ordered]@{}
    }

    foreach ($s in $tree.FindNode("\Data\Streams").Elements) {
        $sname = [string](Get-Prop $s "Name")
        $o = [ordered]@{}
        $outNode = $tree.FindNode("\Data\Streams\$sname\Output")
        if ($outNode) { Walk $outNode "" 0 $o }
        $result.streams[$sname] = [ordered]@{ output = $o }
    }

    foreach ($b in $tree.FindNode("\Data\Blocks").Elements) {
        $bname = [string](Get-Prop $b "Name")
        $type = $null
        try { $type = Clean $b.AttributeValue(6) } catch {}
        $ports = [ordered]@{}
        $portsNode = $tree.FindNode("\Data\Blocks\$bname\Ports")
        if ($portsNode) {
            foreach ($p in $portsNode.Elements) {
                $names = @(); foreach ($st in $p.Elements) { $names += [string](Get-Prop $st "Name") }
                $ports[[string](Get-Prop $p "Name")] = $names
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
    # Run-Status is skipped on purpose: it holds user and computer names
    foreach ($path in @("\Data\Results Summary\Convergence")) {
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
