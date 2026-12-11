param([Parameter(Mandatory)][string]$Installer, [Parameter(Mandatory)][string]$Output)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;

public static class InnoCapture {
    [StructLayout(LayoutKind.Sequential)]
    public struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")]
    public static extern bool GetWindowRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll")]
    public static extern bool PrintWindow(IntPtr window, IntPtr target, uint flags);
}
'@
$process = Start-Process -FilePath $Installer -PassThru
try {
    for ($i = 0; $i -lt 40; $i++) {
        $process.Refresh()
        if ($process.HasExited) { throw 'The interactive installer exited before capture.' }
        if ($process.MainWindowHandle -ne 0) { break }
        Start-Sleep -Milliseconds 250
    }
    $handle = $process.MainWindowHandle
    $rect = New-Object InnoCapture+Rect
    if ($handle -eq 0 -or ![InnoCapture]::GetWindowRect($handle, [ref]$rect)) {
        throw 'The runner did not expose the interactive installer window.'
    }
    $bitmap = [System.Drawing.Bitmap]::new(($rect.Right - $rect.Left), ($rect.Bottom - $rect.Top))
    try {
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        try {
            $dc = $graphics.GetHdc()
            try {
                $captured = [InnoCapture]::PrintWindow($handle, $dc, 2)
            } finally { $graphics.ReleaseHdc($dc) }
            if (!$captured) { throw 'Window capture was unavailable.' }
        } finally { $graphics.Dispose() }
        $colors = [Collections.Generic.HashSet[int]]::new()
        for ($y = 0; $y -lt $bitmap.Height; $y += 16) {
            for ($x = 0; $x -lt $bitmap.Width; $x += 16) {
                $null = $colors.Add($bitmap.GetPixel($x, $y).ToArgb())
            }
        }
        if ($colors.Count -lt 5) { throw 'Window capture returned a blank image.' }
        $bitmap.Save($Output, [Drawing.Imaging.ImageFormat]::Png)
    } finally { $bitmap.Dispose() }
} finally {
    if (!$process.HasExited) {
        Stop-Process -Id $process.Id -Force
        $process.WaitForExit()
    }
}
