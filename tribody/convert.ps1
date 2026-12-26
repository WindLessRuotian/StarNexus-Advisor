# 用 WPS（没有就用微软 Office）在后台把文档转成 PDF。只读打开，禁用宏，不碰用户已经打开的文档。
param([string]$Kind, [string]$In, [string]$Out)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$names = @{ word = 'KWps.Application', 'Word.Application'; excel = 'KET.Application', 'Excel.Application'; ppt = 'KWPP.Application', 'PowerPoint.Application' }[$Kind]
$app = $null
foreach ($n in $names) { try { $app = New-Object -ComObject $n; break } catch {} }
if (-not $app) { [Console]::Error.WriteLine('no office'); exit 3 }
try {
  try { $app.AutomationSecurity = 3 } catch {}
  try { $app.DisplayAlerts = 0 } catch {}
  switch ($Kind) {
    'word'  { $all = $app.Documents; $doc = $all.Open($In, $false, $true, $false); try { $doc.ExportAsFixedFormat($Out, 17) } finally { $doc.Close(0) } }
    'excel' { $all = $app.Workbooks; $doc = $all.Open($In, 0, $true); try { $doc.ExportAsFixedFormat(0, $Out) } finally { $doc.Close($false) } }
    'ppt'   { $all = $app.Presentations; $doc = $all.Open($In, -1, 0, 0); try { $doc.SaveAs($Out, 32) } finally { $doc.Close() } }
  }
} finally {
  # 用户自己开着文档时，这可能是同一个程序，不能替他关掉。
  try { if ($all.Count -eq 0 -and ($Kind -eq 'ppt' -or -not $app.Visible)) { $app.Quit() } } catch {}
}
