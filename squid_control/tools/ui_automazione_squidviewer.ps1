Add-Type -AssemblyName System.Drawing, System.Windows.Forms
Add-Type @'
using System; using System.Text; using System.Collections.Generic; using System.Runtime.InteropServices;
public class U {
  public struct RECT { public int L, T, R, B; }
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc p, IntPtr l);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
  public static List<string> Wins(uint pid) {
    var l = new List<string>();
    EnumWindows((h, p) => { uint q; GetWindowThreadProcessId(h, out q);
      if (q == pid && IsWindowVisible(h)) { var sb = new StringBuilder(256); GetWindowText(h, sb, 256); RECT r; GetWindowRect(h, out r);
        l.Add(h.ToInt64() + "|" + sb + "|" + r.L + "," + r.T + "," + r.R + "," + r.B); } return true; }, IntPtr.Zero);
    return l; }
}
'@
[U]::SetProcessDPIAware() | Out-Null
$script:sp = "$env:TEMP\claude\7dee1d44a87c74e9\e0abb677-f8e8-47e7-9057-d827667a872f\scratchpad"
$script:log = "$sp\actions.log"
function Get-Wins { $p = (Get-Process SQUIDViewer).Id; [U]::Wins($p) }
function Find-Win($title) { foreach ($w in Get-Wins) { $a = $w -split '\|'; if ($a[1] -like "*$title*") { return $a } } }
# porta la finestra in primo piano (topmost) oppure la rilascia
function Top-Win($title, [switch]$Release) { $a = Find-Win $title; if (-not $a) { "finestra '$title' non trovata"; return }
  $after = if ($Release) { [IntPtr](-2) } else { [IntPtr](-1) }
  [U]::SetWindowPos([IntPtr][long]$a[0], $after, 0, 0, 0, 0, 0x0013) | Out-Null }
function Move-Win($title, $x, $y) { $a = Find-Win $title; [U]::SetWindowPos([IntPtr][long]$a[0], [IntPtr]::Zero, $x, $y, 0, 0, 0x0015) | Out-Null }
function Shot($title, $name = 'shot') { $f = "$sp\$name.png"
  if ($title) { $a = Find-Win $title; $r = $a[2] -split ','; $x=[int]$r[0]; $y=[int]$r[1]; $w=[int]$r[2]-$x; $h=[int]$r[3]-$y }
  else { $b = [System.Windows.Forms.SystemInformation]::VirtualScreen; $x=$b.Left; $y=$b.Top; $w=$b.Width; $h=$b.Height }
  $bmp = New-Object Drawing.Bitmap $w, $h; $g = [Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($x, $y, 0, 0, $bmp.Size); $bmp.Save($f); $g.Dispose(); $bmp.Dispose()
  "shot $title origin=$x,$y size=${w}x$h -> $f" }
# click a coordinate relative alla finestra indicata
function Click($title, $x, $y, $note = '', [switch]$Double) { $a = Find-Win $title; $r = $a[2] -split ','; $ax = [int]$r[0] + $x; $ay = [int]$r[1] + $y
  [U]::SetCursorPos($ax, $ay) | Out-Null; Start-Sleep -Milliseconds 120
  $n = if ($Double) { 2 } else { 1 }
  for ($i = 0; $i -lt $n; $i++) { [U]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 40; [U]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 60 }
  Add-Content $log ("{0:yyyy-MM-dd HH:mm:ss.fff}`tCLICK`t{1}`t{2},{3}`t{4}" -f (Get-Date), $title, $x, $y, $note) }
function Keys($k, $note = '') { [System.Windows.Forms.SendKeys]::SendWait($k); Add-Content $log ("{0:yyyy-MM-dd HH:mm:ss.fff}`tKEYS`t{1}`t{2}" -f (Get-Date), $k, $note) }
function Note($t) { Add-Content $log ("{0:yyyy-MM-dd HH:mm:ss.fff}`tNOTE`t{1}" -f (Get-Date), $t) }

function Region-Hash($title, $x, $y, $w = 110, $h = 18) { $a = Find-Win $title; $r = $a[2] -split ','; $ax = [int]$r[0] + $x - 70; $ay = [int]$r[1] + $y - 9
  $bmp = New-Object Drawing.Bitmap $w, $h; $g = [Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($ax, $ay, 0, 0, $bmp.Size)
  $sb = New-Object Text.StringBuilder; for ($i = 0; $i -lt $w; $i += 2) { for ($j = 0; $j -lt $h; $j += 2) { [void]$sb.Append(($bmp.GetPixel($i, $j).R -shr 5)) } }
  $g.Dispose(); $bmp.Dispose(); $sb.ToString() }
# passa tutte le voci di un menu a tendina: va alla prima, poi scende finche' il menu torna alla prima
function Cycle-Ring($title, $x, $y, $name, $max = 25, $wait = 2500) {
  Click $title $x $y "${name}: apri menu"; Start-Sleep -Milliseconds 700; Shot '' "menu_$($name -replace '[^A-Za-z0-9]','_')" | Out-Null
  Keys '{HOME}{ENTER}' "${name}: prima voce (indice 0)"; Start-Sleep -Milliseconds $wait
  $first = Region-Hash $title $x $y; $n = 0
  for ($i = 1; $i -le $max; $i++) { Click $title $x $y "${name}: apri menu"; Start-Sleep -Milliseconds 500; Keys '{DOWN}{ENTER}' "${name}: voce indice $i"; Start-Sleep -Milliseconds $wait
    if ((Region-Hash $title $x $y) -eq $first) { $n = $i; break } }
  Note "${name}: fine ciclo, $n voci, tornato alla prima"; "${name}: $n voci" }
function Toggle($title, $x, $y, $name, $wait = 2500) { Click $title $x $y "${name}: interruttore (1)"; Start-Sleep -Milliseconds $wait; Click $title $x $y "${name}: interruttore (2, ripristino)"; Start-Sleep -Milliseconds $wait }


# seleziona la voce di indice $i (0 = prima) di un menu a tendina
function Set-Ring($title, $x, $y, $name, $i, $wait = 2500) { Click $title $x $y "${name}: apri menu"; Start-Sleep -Milliseconds 600
  Keys ('{HOME}' + ('{DOWN}' * $i) + '{ENTER}') "${name}: voce indice $i"; Start-Sleep -Milliseconds $wait }
# passa tutte le voci 1..count-1 e poi torna alla voce $back
function Walk-Ring($title, $x, $y, $name, $count, $back = 0) { for ($i = 1; $i -lt $count; $i++) { Set-Ring $title $x $y $name $i }; Set-Ring $title $x $y $name $back; "${name}: fatto ($count voci, lasciato su indice $back)" }
function Peek-Ring($title, $x, $y, $name) { Click $title $x $y "${name}: apri menu (solo lettura voci)"; Start-Sleep -Milliseconds 700; Shot '' 'full' | Out-Null; Keys '{ESC}' "${name}: chiudi menu"; Start-Sleep -Milliseconds 400 }

function ShotRect($x, $y, $w, $h, $name) { $bmp = New-Object Drawing.Bitmap $w, $h; $g = [Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($x, $y, 0, 0, $bmp.Size); $bmp.Save("$sp\$name.png"); $g.Dispose(); $bmp.Dispose() }
# apre i menu indicati, li fotografa affiancati in un'unica immagine e li richiude
function Peek-Rings($title, $pts, $name, $cw = 230, $ch = 560) { $a = Find-Win $title; $r = $a[2] -split ','; $n = $pts.Count
  $big = New-Object Drawing.Bitmap ($cw * $n), $ch; $bg = [Drawing.Graphics]::FromImage($big); $k = 0
  foreach ($p in $pts) { Click $title $p[0] $p[1] "peek menu"; Start-Sleep -Milliseconds 700
    $sx = [int]$r[0] + $p[0] - 90; $sy = [Math]::Max(0, [Math]::Min([int]$r[1] + $p[1] - 280, 1080 - $ch))
    $bg.CopyFromScreen($sx, $sy, $cw * $k, 0, (New-Object Drawing.Size $cw, $ch)); $k++
    Keys '{ESC}' 'chiudi menu'; Start-Sleep -Milliseconds 400 }
  $big.Save("$sp\$name.png"); $bg.Dispose(); $big.Dispose() }

function Set-Num($title, $x, $y, $name, $val, $wait = 2500) { Click $title $x $y "${name}: campo"; Start-Sleep -Milliseconds 300; Keys '^a' "${name}: seleziona tutto"; Start-Sleep -Milliseconds 150
  Keys "$val{ENTER}" "${name} = $val"; Start-Sleep -Milliseconds $wait }

function Set-Num($title, $x, $y, $name, $val, $wait = 2500) { Click $title $x $y "${name}: doppio click sul campo" -Double; Start-Sleep -Milliseconds 400
  Keys "$val{ENTER}" "${name} = $val"; Start-Sleep -Milliseconds $wait }
