"""Owned synthetic canvas for opt-in stroke-block Windows QA."""
import ctypes, json, secrets
from ctypes import wintypes
STROKES=[((80,80),(220,80)),((110,120),(110,150)),((160,120),(160,150)),((210,120),(210,150)),((80,210),(220,210))]
PATH_STROKES=[((80,80),(220,80)),((220,80),(220,150)),((220,150),(160,150)),((160,150),(160,210)),((160,210),(80,210))]
def fixture_1(root, held_out=False, connected=False):
    strokes=([((65,65),(95,65)),((125,95),(137,95)),((180,130),(196,130)),
              ((230,160),(238,160)),((100,205),(126,205))] if held_out else (PATH_STROKES if connected else STROKES))
    width,height=(480,290) if held_out else (620,340)
    targets=",".join("@("+",".join(str(v) for pt in (a,b) for v in pt)+")" for a,b in strokes)
    midpoints=",".join(f"@({(a[0]+b[0])//2},{(a[1]+b[1])//2})" for a,b in strokes)
    hover_point=(300,120)
    variant_ps="$true" if held_out else "$false"
    nonce=secrets.token_hex(6)
    title=f"JayFlow Synthetic Canvas {nonce}"
    marker=root/"ink.json"; geom=root/"geometry.json"; script=root/"canvas.ps1"; phase=root/"fixture-stage.txt"
    esc=lambda p:str(p).replace("'","''")
    script.write_text(f"""
$ErrorActionPreference = 'Stop'
[IO.File]::WriteAllText('{esc(phase)}','started')
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[IO.File]::WriteAllText('{esc(phase)}','assemblies-loaded')
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class Dpi {{ [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value); }}
'@
[void][Dpi]::SetProcessDpiAwarenessContext([IntPtr](-4))
[IO.File]::WriteAllText('{esc(phase)}','dpi-ready')
$form=New-Object Windows.Forms.Form
$form.Text='{title}'
$form.AutoScaleMode=[Windows.Forms.AutoScaleMode]::None
$form.ClientSize=New-Object Drawing.Size({width},{height})
$variant={variant_ps}
$form.StartPosition='CenterScreen';$form.TopMost=$true
if($variant){{
 $area=[Windows.Forms.Screen]::PrimaryScreen.WorkingArea
 $form.StartPosition='Manual'
 $form.Location=[Drawing.Point]::new($area.X+35,$area.Y+70)
}}
$canvas=New-Object Windows.Forms.Panel
$canvas.Dock='Fill';$canvas.BackColor=[Drawing.Color]::White
$form.Controls.Add($canvas)
$bmp=New-Object Drawing.Bitmap({width},{height})
$g=[Drawing.Graphics]::FromImage($bmp)
$g.Clear([Drawing.Color]::White)
$state=@{{down=0;up=0;moves=0;dragging=$false;x=0;y=0;hover=$false;endpoints=@();start=@()}}
$targets=@({targets})
$midpoints=@({midpoints})
$utf8=[System.Text.UTF8Encoding]::new($false)
$markerPath='{esc(marker)}'
function InkNear($x,$y,$radius=3) {{
  for($dx=-$radius;$dx -le $radius;$dx++) {{
    for($dy=-$radius;$dy -le $radius;$dy++) {{
      $p=$bmp.GetPixel($x+$dx,$y+$dy)
      if ($p.R -lt 180 -and $p.G -lt 180 -and $p.B -lt 180) {{ return $true }}
    }}
  }}
  return $false
}}
function ReportInk {{
  $results=@()
  if($variant){{
   foreach($line in $targets){{
    $ok=$true
    foreach($t in @(0.2,0.5,0.8)){{
     $x=[int][Math]::Round($line[0]+($line[2]-$line[0])*$t)
     $y=[int][Math]::Round($line[1]+($line[3]-$line[1])*$t)
     $ok=$ok -and (InkNear $x $y 1)
    }}
    $results+=$ok
   }}
  }}else{{foreach($pt in $midpoints){{$results+=(InkNear $pt[0] $pt[1])}}}}
  $report=@{{down=$state.down;up=$state.up;moves=$state.moves;ink=$results;stray=(InkNear 300 250);hover=$state.hover;hover_ink=(InkNear 300 120 1);endpoints=$state.endpoints}}
  [IO.File]::WriteAllText($markerPath,($report|ConvertTo-Json -Depth 5 -Compress),$utf8)
}}
$canvas.Add_Paint({{param($sender,$eventArgs);$eventArgs.Graphics.DrawImageUnscaled($bmp,0,0)}})
$canvas.Add_MouseDown({{param($sender,$e)
 if($e.Button -ne [Windows.Forms.MouseButtons]::Left){{return}}
 $state.down++;$state.dragging=$true;$state.x=$e.X;$state.y=$e.Y;$state.start=@($e.X,$e.Y)
}})
$canvas.Add_MouseMove({{param($sender,$e)
 if(!$state.dragging -or $e.Button -ne [Windows.Forms.MouseButtons]::Left){{
  if($variant -and !$state.hover -and !$state.dragging -and [Math]::Abs($e.X-300) -le 2 -and [Math]::Abs($e.Y-120) -le 2){{
   $state.hover=$true;ReportInk
  }}
  return
 }}
 $state.moves++
 $pen=New-Object Drawing.Pen([Drawing.Color]::Black,1)
 $g.DrawLine($pen,$state.x,$state.y,$e.X,$e.Y);$pen.Dispose()
 $state.x=$e.X;$state.y=$e.Y;$canvas.Invalidate()
}})
$canvas.Add_MouseUp({{param($sender,$e)
 if(!$state.dragging){{return}}
 $pen=New-Object Drawing.Pen([Drawing.Color]::Black,1)
 $g.DrawLine($pen,$state.x,$state.y,$e.X,$e.Y);$pen.Dispose()
 $state.up++;$state.dragging=$false
 $state.endpoints+=,@($state.start[0],$state.start[1],$e.X,$e.Y)
 $canvas.Invalidate();$canvas.Update()
 ReportInk
}})
$form.Add_Shown({{
 [IO.File]::WriteAllText('{esc(phase)}','shown')
 $form.Activate()
 $pt=$canvas.PointToScreen([Drawing.Point]::new(0,0))
 $v=[Windows.Forms.SystemInformation]::VirtualScreen
 $geometry=@{{x=$pt.X;y=$pt.Y;w=$canvas.Width;h=$canvas.Height;vx=$v.X;vy=$v.Y;vw=$v.Width;vh=$v.Height;monitors=[Windows.Forms.Screen]::AllScreens.Count}}
 [IO.File]::WriteAllText('{esc(geom)}',($geometry|ConvertTo-Json -Compress),$utf8)
 ReportInk
 [IO.File]::WriteAllText('{esc(phase)}','ready')
}})
[IO.File]::WriteAllText('{esc(phase)}','form-ready')
[void]$form.ShowDialog()
$g.Dispose();$bmp.Dispose()
""",encoding="utf-8")
    return title, marker, geom, script

def foreground(title, pid):
    api=ctypes.WinDLL("user32",use_last_error=True)
    api.GetForegroundWindow.restype=wintypes.HWND
    api.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    api.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    hwnd=api.GetForegroundWindow()
    buf=ctypes.create_unicode_buffer(256); owner=wintypes.DWORD()
    if hwnd:
        api.GetWindowTextW(hwnd,buf,len(buf));api.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
    return buf.value==title, owner.value==pid

def read_json(path):
    try:
        d=json.loads(path.read_text(encoding="utf-8-sig"))
        return d if isinstance(d,dict) else None
    except (OSError,UnicodeError,ValueError):
        return None

