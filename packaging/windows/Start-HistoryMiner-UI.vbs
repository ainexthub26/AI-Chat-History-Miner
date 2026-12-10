' AI-Chat-History-Miner - launches the local browser UI without a console.
Option Explicit

Dim files, shell, root, python, script
Set files = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = files.GetParentFolderName(WScript.ScriptFullName)
python = files.BuildPath(root, "python\pythonw.exe")
script = files.BuildPath(root, "history-miner\scripts\history_miner_ui.py")

If Not files.FileExists(python) Or Not files.FileExists(script) Then
    MsgBox "Extract the whole AI Chat History Miner ZIP before opening the shortcut.", vbExclamation, "AI Chat History Miner"
    WScript.Quit 1
End If

shell.CurrentDirectory = root
shell.Run """" & python & """ -B """ & script & """", 0, False
