#requires -Version 5.1
<#
.SYNOPSIS
  Build the demo contact sheet from the Phase 8 UI screenshots.

.DESCRIPTION
  Composes empty, answered, refused, and mobile states into a single PNG at
  demo\screenshots\demo-states.png. Full-resolution files stay in
  frontend\screenshots\.

.EXAMPLE
  .\demo\make-contact-sheet.ps1
#>
[CmdletBinding()]
param(
    [string]$ScreenshotsDir = "",
    [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing

$Root = Split-Path -Parent $PSScriptRoot
if (-not $ScreenshotsDir) {
    $ScreenshotsDir = Join-Path $Root "frontend\screenshots"
}
if (-not $OutputPath) {
    $OutputPath = Join-Path $PSScriptRoot "screenshots\demo-states.png"
}

$panels = @(
    @{ Title = "Empty state - desktop";        File = "01-empty-desktop.png";   AreaHeight = 562 },
    @{ Title = "Answered - desktop";           File = "02-answered-desktop.png"; AreaHeight = 562 },
    @{ Title = "Refused - desktop";            File = "03-refused-desktop.png"; AreaHeight = 700 },
    @{ Title = "Answered - mobile (390 px)";   File = "07-answered-mobile.png"; AreaHeight = 700 }
)

foreach ($panel in $panels) {
    $panel.Path = Join-Path $ScreenshotsDir $panel.File
    if (-not (Test-Path $panel.Path)) {
        throw "Missing screenshot: $($panel.Path). Run the Phase 8 UI capture first."
    }
}

# Layout constants (pixels).
$padding = 48
$gap = 32
$cellWidth = 1000
$titleHeight = 34
$labelFontSize = 17
$headerHeight = 104
$footerHeight = 56

$rowHeights = @()
foreach ($index in 0, 2) {
    $rowHeights += $titleHeight + $panels[$index].AreaHeight
}
$canvasWidth = $padding * 2 + $cellWidth * 2 + $gap
$canvasHeight = $padding + $headerHeight + ($rowHeights[0] + $rowHeights[1]) + $gap + $footerHeight

$background = [System.Drawing.ColorTranslator]::FromHtml("#f4f7f5")
$cardColor = [System.Drawing.ColorTranslator]::FromHtml("#ffffff")
$borderColor = [System.Drawing.ColorTranslator]::FromHtml("#dfe8e2")
$titleColor = [System.Drawing.ColorTranslator]::FromHtml("#17211b")
$mutedColor = [System.Drawing.ColorTranslator]::FromHtml("#5b6b62")
$accentColor = [System.Drawing.ColorTranslator]::FromHtml("#00875a")

$bitmap = New-Object System.Drawing.Bitmap($canvasWidth, $canvasHeight)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
$graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
$graphics.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
$graphics.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::ClearTypeGridFit
$graphics.Clear($background)

$titleFont = New-Object System.Drawing.Font("Segoe UI", 28, [System.Drawing.FontStyle]::Bold)
$subtitleFont = New-Object System.Drawing.Font("Segoe UI", 14, [System.Drawing.FontStyle]::Regular)
$labelFont = New-Object System.Drawing.Font("Segoe UI", $labelFontSize, [System.Drawing.FontStyle]::Bold)
$footerFont = New-Object System.Drawing.Font("Segoe UI", 12, [System.Drawing.FontStyle]::Regular)

$titleBrush = New-Object System.Drawing.SolidBrush($titleColor)
$mutedBrush = New-Object System.Drawing.SolidBrush($mutedColor)
$accentBrush = New-Object System.Drawing.SolidBrush($accentColor)
$cardBrush = New-Object System.Drawing.SolidBrush($cardColor)
$borderPen = New-Object System.Drawing.Pen($borderColor, 1)

$graphics.DrawString("Groww / HDFC MF facts-only FAQ - demo states", $titleFont, $titleBrush, $padding, $padding)
$graphics.DrawString(
    "One citation per answer - facts only - no investment advice. Full-resolution states: frontend/screenshots/",
    $subtitleFont,
    $mutedBrush,
    $padding,
    ($padding + 44)
)
$graphics.FillRectangle($accentBrush, $padding, ($padding + 74), 56, 3)

$y = $padding + $headerHeight
$index = 0
foreach ($row in 0, 1) {
    $rowHeight = $rowHeights[$row]
    $imageHeight = $panels[$row * 2].AreaHeight
    for ($column = 0; $column -lt 2; $column++) {
        $panel = $panels[$index]
        $x = $padding + $column * ($cellWidth + $gap)

        $graphics.DrawString($panel.Title, $labelFont, $titleBrush, $x, $y)

        $imageTop = $y + $titleHeight
        $graphics.FillRectangle($cardBrush, $x, $imageTop, $cellWidth, $imageHeight)
        $graphics.DrawRectangle($borderPen, $x, $imageTop, $cellWidth, $imageHeight)

        $image = [System.Drawing.Image]::FromFile($panel.Path)
        try {
            $scaleWidth = $cellWidth / $image.Width
            $scaleHeight = $imageHeight / $image.Height
            $scale = [Math]::Min($scaleWidth, $scaleHeight)
            $drawWidth = [int][Math]::Round($image.Width * $scale)
            $drawHeight = [int][Math]::Round($image.Height * $scale)
            $drawX = $x + [int](($cellWidth - $drawWidth) / 2)
            $drawY = $imageTop + [int](($imageHeight - $drawHeight) / 2)
            $graphics.DrawImage($image, $drawX, $drawY, $drawWidth, $drawHeight)
        } finally {
            $image.Dispose()
        }

        $index++
    }
    $y += $rowHeight + $gap
}

$graphics.DrawString(
    "Facts-only. No investment advice.   Scorecard: backend/eval/scorecard.png",
    $footerFont,
    $mutedBrush,
    $padding,
    ($canvasHeight - 40)
)

$outputDir = Split-Path -Parent $OutputPath
if ($outputDir) { New-Item -ItemType Directory -Path $outputDir -Force | Out-Null }
$bitmap.Save($OutputPath, [System.Drawing.Imaging.ImageFormat]::Png)

$graphics.Dispose()
$bitmap.Dispose()
$titleFont.Dispose()
$subtitleFont.Dispose()
$labelFont.Dispose()
$footerFont.Dispose()
$titleBrush.Dispose()
$mutedBrush.Dispose()
$accentBrush.Dispose()
$cardBrush.Dispose()
$borderPen.Dispose()

$file = Get-Item $OutputPath
Write-Host ("wrote {0} ({1}x{2}, {3:N1} KB)" -f $file.FullName, $canvasWidth, $canvasHeight, ($file.Length / 1KB)) -ForegroundColor Green
