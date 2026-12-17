# Gera os icones do app (PNG + ICO) sem dependencia externa: so System.Drawing.
# Uso: powershell -NoProfile -ExecutionPolicy Bypass -File make-icons.ps1
Add-Type -AssemblyName System.Drawing

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path

function New-RexPng([int]$size) {
    $bmp = New-Object System.Drawing.Bitmap($size, $size)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.Clear([System.Drawing.Color]::FromArgb(20, 22, 26))
    $g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAlias
    $px = [single]($size * 0.62)
    $font = New-Object System.Drawing.Font('Consolas', $px, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
    $brush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(74, 222, 128))
    $sz = $g.MeasureString('R', $font)
    $x = [single](($size - $sz.Width) / 2)
    $y = [single](($size - $sz.Height) / 2)
    $g.DrawString('R', $font, $brush, $x, $y)
    $ms = New-Object System.IO.MemoryStream
    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose()
    $bmp.Dispose()
    return $ms.ToArray()
}

$png32 = New-RexPng 32
$png128 = New-RexPng 128
$png256 = New-RexPng 256

[System.IO.File]::WriteAllBytes((Join-Path $dir '32x32.png'), $png32)
[System.IO.File]::WriteAllBytes((Join-Path $dir '128x128.png'), $png128)
[System.IO.File]::WriteAllBytes((Join-Path $dir 'icon.png'), $png256)

# ICO com PNG embutido (formato aceito desde o Vista): header 6 bytes + 1 entrada de 16.
$head = @(
    0, 0,                                   # reserved
    1, 0,                                   # tipo 1 = ICO
    1, 0,                                   # 1 imagem
    32, 32,                                 # largura, altura
    0, 0,                                   # paleta, reservado
    1, 0, 32, 0,                            # planos, bits por pixel (LE)
    0, 0, 0, 0,                             # tamanho (preenchido abaixo)
    22, 0, 0, 0                             # offset dos dados
)
$size = $png32.Length
$head[14] = [byte]($size -band 0xFF)
$head[15] = [byte](($size -shr 8) -band 0xFF)
$head[16] = [byte](($size -shr 16) -band 0xFF)
$head[17] = [byte](($size -shr 24) -band 0xFF)
$bytes = New-Object 'System.Collections.Generic.List[byte]'
$bytes.AddRange([byte[]]$head)
$bytes.AddRange([byte[]]$png32)
[System.IO.File]::WriteAllBytes((Join-Path $dir 'icon.ico'), $bytes.ToArray())

Get-ChildItem $dir -Include *.png, *.ico -Recurse | Select-Object Name, Length
