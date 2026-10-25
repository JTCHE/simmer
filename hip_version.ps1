# Print the Houdini version that saved a .hip (e.g. 21.0.829), or nothing.
# A directory means its newest .hip, the same rule simmer.py uses.
param([string]$Hip)
if (Test-Path -LiteralPath $Hip -PathType Container) {
    $Hip = Get-ChildItem -LiteralPath $Hip -File |
        Where-Object { $_.Extension -in '.hip', '.hipnc', '.hiplc' -and -not $_.Name.StartsWith('.simmer_') } |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName
}
if (-not $Hip -or -not (Test-Path -LiteralPath $Hip -PathType Leaf)) { exit 0 }
$buffer = New-Object byte[] 65536
$stream = [IO.File]::OpenRead($Hip)
$count = $stream.Read($buffer, 0, $buffer.Length)
$stream.Close()
$head = [Text.Encoding]::GetEncoding(28591).GetString($buffer, 0, $count)
if ($head -match "_HIP_SAVEVERSION = '([^']+)'") { $Matches[1] }
