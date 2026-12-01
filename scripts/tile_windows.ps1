param(
    [Parameter(Mandatory = $true)]
    [string]$SlotsJsonFile
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class WinTiler {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiContext);

    [DllImport("user32.dll")]
    public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetWindowTextLength(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

    public static List<KeyValuePair<IntPtr, string>> ListVisibleChromeWindows() {
        var list = new List<KeyValuePair<IntPtr, string>>();
        var clsBuf = new StringBuilder(256);
        EnumWindows((hWnd, lParam) => {
            if (!IsWindowVisible(hWnd)) return true;
            clsBuf.Clear();
            GetClassName(hWnd, clsBuf, clsBuf.Capacity);
            if (clsBuf.ToString() != "Chrome_WidgetWin_1") return true;
            int len = GetWindowTextLength(hWnd);
            if (len <= 0) return true;
            var sb = new StringBuilder(len + 1);
            GetWindowText(hWnd, sb, sb.Capacity);
            list.Add(new KeyValuePair<IntPtr, string>(hWnd, sb.ToString()));
            return true;
        }, IntPtr.Zero);
        return list;
    }
}
"@

# Enable Per-Monitor V2 DPI awareness so coordinates match physical screen pixels 1:1
[WinTiler]::SetProcessDpiAwarenessContext([IntPtr](-4)) | Out-Null

$raw = Get-Content -LiteralPath $SlotsJsonFile -Raw -Encoding UTF8
$slots = $raw | ConvertFrom-Json
if ($slots -isnot [System.Array]) {
    $slots = @($slots)
}

$windows = [WinTiler]::ListVisibleChromeWindows()
$results = @{}

$HWND_TOP = [IntPtr]::Zero
$SWP_SHOWWINDOW = [uint32]0x0040
$SW_RESTORE = 9

foreach ($slot in $slots) {
    $tag = [string]$slot.titleTag
    $matched = $null
    foreach ($w in $windows) {
        if ($w.Value.Contains($tag)) {
            $matched = $w
            break
        }
    }
    if ($null -ne $matched) {
        [WinTiler]::ShowWindow($matched.Key, $SW_RESTORE) | Out-Null
        [WinTiler]::SetWindowPos(
            $matched.Key,
            $HWND_TOP,
            [int]$slot.x,
            [int]$slot.y,
            [int]$slot.width,
            [int]$slot.height,
            $SWP_SHOWWINDOW
        ) | Out-Null
        $results[$tag] = @{
            found  = $true
            hwnd   = [int64]$matched.Key
            title  = $matched.Value
            x      = [int]$slot.x
            y      = [int]$slot.y
            width  = [int]$slot.width
            height = [int]$slot.height
        }
    } else {
        $results[$tag] = @{
            found = $false
            hwnd  = 0
            title = ""
        }
    }
}

$results | ConvertTo-Json -Depth 5 -Compress
