Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoDir = fso.GetParentFolderName(scriptDir)
pythonw = repoDir & "\.venv\Scripts\pythonw.exe"
WshShell.Environment("Process")("BOKEH_RESOURCES") = "server"
If fso.FileExists(pythonw) Then
  cmd = """" & pythonw & """ -m decompstat_studio.cli --host 127.0.0.1 --port 5071 --cache-mb 512 --show"
Else
  cmd = "decompstat-studio --host 127.0.0.1 --port 5071 --cache-mb 512 --show"
End If
WshShell.Run cmd, 0, False
