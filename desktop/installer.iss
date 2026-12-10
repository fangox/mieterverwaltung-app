; Installer fuer die Mieterverwaltung unter Windows (Inno Setup 6).
; Gebaut von desktop/build_windows.sh nach PyInstaller:
;   iscc /DAppVersion=v2026.12.09-19 /DNumVersion=2026.12.9.19 installer.iss
;
; Installiert nur fuer den angemeldeten Benutzer (keine Administratorrechte noetig)
; nach %LOCALAPPDATA%\Programs\Mieterverwaltung, legt einen Startmenue-Eintrag und
; auf Wunsch ein Desktop-Symbol an. Die Daten liegen getrennt davon in
; %APPDATA%\Mieterverwaltung und bleiben bei Update und Deinstallation erhalten.

#ifndef AppVersion
  #define AppVersion "v0"
#endif
#ifndef NumVersion
  #define NumVersion "0.0.0.0"
#endif

[Setup]
AppId={{6F1C2B7E-4D3A-4E8B-9A51-2C7D0E9F4B13}
AppName=Mieterverwaltung
AppVersion={#AppVersion}
AppVerName=Mieterverwaltung {#AppVersion}
AppPublisher=Mieterverwaltung (Open Source, AGPL-3.0)
AppPublisherURL=https://mieterverwaltung.org
AppSupportURL=https://github.com/fangox/mieterverwaltung-app
VersionInfoVersion={#NumVersion}
VersionInfoProductName=Mieterverwaltung
VersionInfoProductVersion={#NumVersion}
VersionInfoDescription=Mieterverwaltung Setup
InfoBeforeFile=installer-hinweis.txt
DefaultDirName={autopf}\Mieterverwaltung
DefaultGroupName=Mieterverwaltung
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=Mieterverwaltung-{#AppVersion}-windows-x64-setup
SetupIconFile=Mieterverwaltung.ico
UninstallDisplayIcon={app}\Mieterverwaltung.exe
UninstallDisplayName=Mieterverwaltung
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=no

[Languages]
Name: "de"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "Symbol auf dem Desktop anlegen"; GroupDescription: "Zusätzliche Symbole:"

[InstallDelete]
; Programmteile der Vorversion entfernen (die Daten liegen woanders)
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\Mieterverwaltung\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Mieterverwaltung"; Filename: "{app}\Mieterverwaltung.exe"
Name: "{autodesktop}\Mieterverwaltung"; Filename: "{app}\Mieterverwaltung.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Mieterverwaltung.exe"; Description: "Mieterverwaltung jetzt starten"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/IM Mieterverwaltung.exe /F"; Flags: runhidden; RunOnceId: "AppBeenden"

[Code]
// Eine laufende Mieterverwaltung vor dem Update beenden, sonst sind ihre Dateien gesperrt.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Ergebnis: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/IM Mieterverwaltung.exe /F', '', SW_HIDE, ewWaitUntilTerminated, Ergebnis);
  Sleep(500);
  Result := '';
end;
