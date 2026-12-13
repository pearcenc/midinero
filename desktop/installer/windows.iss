; Per-user program files are separate from app/appdir.py's data directory (#0352).
#ifndef BundleDir
  #error BundleDir is required
#endif
#ifndef AppVersion
  #error AppVersion is required
#endif
#ifndef OutputDir
  #error OutputDir is required
#endif
#ifndef TestInstall
  #define AppIdentity "org.midinero.desktop"
  #define AppLabel "midinero"
#else
  #define AppIdentity "org.midinero.desktop.installer-test"
  #define AppLabel "midinero installer test"
#endif

[Setup]
AppId={#AppIdentity}
AppName={#AppLabel}
AppVersion={#AppVersion}
AppPublisher=midinero
DefaultDirName={localappdata}\Programs\{#AppLabel}
DefaultGroupName={#AppLabel}
PrivilegesRequired=lowest
MinVersion=10.0
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
OutputDir={#OutputDir}
OutputBaseFilename=midinero-{#AppVersion}-windows-x64-setup
#ifdef TestInstall
Compression=lzma2/fast
#else
Compression=lzma2
#endif
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
CloseApplications=yes
RestartApplications=no
SetupMutex={#AppIdentity}.setup
UninstallDisplayIcon={app}\app-{#AppVersion}\midinero.exe
UninstallFilesDir={app}\uninstall
; No uninstall delete rule can touch the independent data directory.

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}\app-{#AppVersion}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppLabel}"; Filename: "{app}\app-{#AppVersion}\midinero.exe"
Name: "{group}\Uninstall {#AppLabel}"; Filename: "{uninstallexe}"
