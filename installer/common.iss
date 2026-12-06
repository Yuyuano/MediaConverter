; ============================================================================
; MediaConverter Inno Setup 公共脚本
; 变体脚本通过 #define 提供 APP_ID / APP_NAME / APP_EXE / APP_SRC / APP_DIR /
; VARIANT_KEY，再 #include 本文件；APP_VERSION 由 build_installer.py 传入
; （ISCC /DAPP_VERSION=5.6.1），保证版本号唯一来源是 core/constants.py。
; ============================================================================

#ifndef APP_VERSION
  #error APP_VERSION is not defined. Use build_installer.py or pass /DAPP_VERSION=x.y.z
#endif

[Setup]
AppId={{{#APP_ID}}
AppName={#APP_NAME}
AppVersion={#APP_VERSION}
AppVerName={#APP_NAME} {#APP_VERSION}
AppPublisher=遇缘
AppPublisherURL=https://github.com/Yuyuano/MediaConverter
AppSupportURL=https://github.com/Yuyuano/MediaConverter
AppUpdatesURL=https://github.com/Yuyuano/MediaConverter/releases
VersionInfoCompany=遇缘
VersionInfoDescription={#APP_NAME} Setup
VersionInfoProductName={#APP_NAME}
VersionInfoProductVersion={#APP_VERSION}
VersionInfoVersion={#APP_VERSION}.0
VersionInfoCopyright=Copyright © 2026 遇缘 · GPLv3
DefaultDirName={autopf}\{#APP_DIR}
DefaultGroupName=MediaConverter
DisableProgramGroupPage=yes
AllowNoIcons=yes
LicenseFile=..\LICENSE
OutputDir=..\dist-release\installer
OutputBaseFilename={#APP_PREFIX}-v{#APP_VERSION}-{#VARIANT_KEY}-setup
SetupIconFile=..\ico\Miku.ico
UninstallDisplayIcon={app}\{#APP_EXE}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes
RestartApplications=no
LanguageDetectionMethod=uilanguage

[Languages]
; 中文语言文件随仓库提供（installer\Languages），不依赖 runner / 本机 Inno Setup 是否带
; 非官方翻译：官方安装包默认只装英文，GitHub runner 上编译会报 Couldn't open include file。
Name: "chs"; MessagesFile: "Languages\ChineseSimplified.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\{#APP_SRC}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "history\*,tmp\*,LICENSE"
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
; 程序把历史 / 临时文件写在安装目录内；所有用户安装时授权普通用户可写
Name: "{app}\history"; Permissions: users-modify
Name: "{app}\tmp"; Permissions: users-modify

[Icons]
Name: "{group}\{#APP_SHORTCUT}"; Filename: "{app}\{#APP_EXE}"; WorkingDir: "{app}"
Name: "{group}\{cm:UninstallProgram,{#APP_NAME}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#APP_SHORTCUT}"; Filename: "{app}\{#APP_EXE}"; WorkingDir: "{app}"; Tasks: desktopicon

#ifdef RUN_AFTER_INSTALL
[Run]
Filename: "{app}\{#APP_EXE}"; Description: "{cm:LaunchProgram,{#APP_NAME}}"; Flags: nowait postinstall skipifsilent
#endif
