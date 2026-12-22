Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoDir = fso.GetParentFolderName(scriptDir)
desktopDir = WshShell.SpecialFolders("Desktop")
shortcutPath = fso.BuildPath(desktopDir, "DecompStat Studio.lnk")
targetPath = fso.BuildPath(repoDir, "launcher\Launch_DecompStat_Studio_Silent.vbs")

If Not fso.FileExists(targetPath) Then
    WScript.Echo "Launcher target not found: " & targetPath
    WScript.Quit 1
End If

Set shortcut = WshShell.CreateShortcut(shortcutPath)
shortcut.TargetPath = targetPath
shortcut.WorkingDirectory = repoDir
shortcut.WindowStyle = 1
shortcut.Description = "Launch DecompStat Studio v0.3.0rc10 on 127.0.0.1:5071"
shortcut.IconLocation = fso.BuildPath(repoDir, ".venv\Scripts\pythonw.exe") & ",0"
shortcut.Save

WScript.Echo "Shortcut: " & shortcutPath
WScript.Echo "Target: " & targetPath
