Option Explicit

Dim fso, wsh, scriptDir, repoRoot, agentPy, envFile, pywPath
Dim candidates, i, cmd

Set fso = CreateObject("Scripting.FileSystemObject")
Set wsh = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoRoot = fso.GetParentFolderName(scriptDir)
agentPy = fso.BuildPath(scriptDir, "pc_agent.py")
envFile = fso.BuildPath(scriptDir, ".env")

If Not fso.FileExists(agentPy) Then
    WScript.Quit 1
End If

If Not fso.FileExists(envFile) Then
    WScript.Quit 1
End If

candidates = Array( _
    fso.BuildPath(repoRoot, ".venv\Scripts\pythonw.exe"), _
    fso.BuildPath(repoRoot, "venv\Scripts\pythonw.exe"), _
    fso.BuildPath(scriptDir, ".venv\Scripts\pythonw.exe"), _
    fso.BuildPath(scriptDir, "venv\Scripts\pythonw.exe") _
)

pywPath = ""
For i = 0 To UBound(candidates)
    If fso.FileExists(candidates(i)) Then
        pywPath = candidates(i)
        Exit For
    End If
Next

If pywPath = "" Then
    pywPath = "pythonw.exe"
End If

wsh.CurrentDirectory = scriptDir
cmd = """" & pywPath & """ """ & agentPy & """"
wsh.Run cmd, 0, False
