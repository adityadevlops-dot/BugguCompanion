**REVIEW BEFORE SHARING** (Privacy redaction was ON)

# WhatsApp Desktop UIA Probe Report

## S0: Environment & Protocol
- **DPI**: `PROCESS_PER_MONITOR_DPI_AWARE (2)`
- **Windows**: `Windows-11-10.0.26300-SP0 | Build 26300 (26H2)`
- **AppxPackage**: `{"Name": "5319275A.WhatsAppDesktop", "Version": "2.2646.103.0", "PackageFamilyName": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm", "InstallLocation": "C:\\Program Files\\WindowsApps\\5319275A.WhatsAppDesktop_2.2646.103.0_x64__cv1g1gvanyjgm"}`
- **Manifest Dependencies**: `["TargetDeviceFamily: {'Name': 'Windows.Universal', 'MinVersion': '10.0.19041.0', 'MaxVersionTested': '10.0.19041.0'}", "TargetDeviceFamily: {'Name': 'Windows.Desktop', 'MinVersion': '10.0.19041.0', 'MaxVersionTested': '10.0.19041.0'}", "PackageDependency: {'Name': 'Microsoft.WindowsAppRuntime.2', 'MinVersion': '2.3.1.0', 'Publisher': 'CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US'}", "PackageDependency: {'Name': 'Microsoft.VCLibs.140.00', 'MinVersion': '14.0.33519.0', 'Publisher': 'CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US'}", "PackageDependency: {'Name': 'Microsoft.VCLibs.140.00.UWPDesktop', 'MinVersion': '14.0.33728.0', 'Publisher': 'CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US'}"]`
- **WhatsApp Processes**: `[{'pid': 39096, 'name': 'WhatsApp.Root.exe', 'exe': 'C:\\Program Files\\WindowsApps\\5319275A.WhatsAppDesktop_2.2646.103.0_x64__cv1g1gvanyjgm\\WhatsApp.Root.exe', 'ppid': 41228}]`
- **Child WebView/Chromium Processes**: `[{'pid': 43424, 'name': 'msedgewebview2.exe', 'exe': 'C:\\Program Files (x86)\\Microsoft\\EdgeWebView\\Application\\158.0.4370.45\\msedgewebview2.exe', 'ppid': 39096}]`
- **Protocol `whatsapp:`**: `NOT_FOUND ([WinError 2] The system cannot find the file specified)`

## S1
- **Windows**: `1` | **Lazy Check**: `{'t0': 183, 't2': 183, 't5': 183, 'grew': False}` | **Framework**: `WebView2/Chromium (FrameworkIds=['Chrome', 'Win32', 'XAML'])`
- **Tree JSON**: `C:\Users\adity\.gemini\antigravity\scratch\buggu\tools\_out\whatsapp_tree_S1.json`
### CANDIDATES
- **HWND `263074`** class=`WinUIDesktopWin32WindowClass` AUMID=`` nodes=`183` (truncated=`False`)
  - `Pane(AutomationId='', Name='')` | unique=`7` | patterns=`[]` | rel=`{'x': 0.0, 'y': 0.0, 'w': 9.6482, 'h': 30.0}`
  - `Pane(AutomationId='WebView', Name='')` | unique=`1` | patterns=`[]` | rel=`{'x': 0.0, 'y': 0.0, 'w': 9.6482, 'h': 30.0}`
  - `Pane(AutomationId='16', Name='Chrome Legacy Window')` | unique=`1` | patterns=`[]` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 9.6482, 'h': 30.0}`
  - `Button(AutomationId='', Name='Chats')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 1.9118, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Calls')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 3.7059, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Status')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 5.4706, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Channels')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 7.2647, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Communities')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 9.0294, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Meta AI')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 11.7059, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Media')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 26.1765, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='You')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 27.9706, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Menu')` | unique=`1` | patterns=`[]` | rel=`{'x': 2.3216, 'y': 2.0, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='New chat')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 2.6533, 'y': 2.0, 'w': 0.2814, 'h': 1.6471}`
  - `Edit(AutomationId='_r_d_', Name='Search or start a new chat')` | unique=`1` | patterns=`['Value', 'Text']` | rel=`{'x': 0.9146, 'y': 4.5882, 'w': 2.0201, 'h': 0.8529}` edit={'value_len': 0, 'equals_test': False}
  - `Button(AutomationId='all-filter', Name='All')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.5829, 'y': 6.2059, 'w': 0.3015, 'h': 1.3235}`
  - `Button(AutomationId='label_item_1', Name='Unread 171')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.9347, 'y': 6.2059, 'w': 0.6633, 'h': 1.3235}`
  - `Button(AutomationId='label_item_2', Name='Favourites')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 1.6482, 'y': 6.2059, 'w': 0.6482, 'h': 1.3235}`
  - `Button(AutomationId='additional-filters', Name='More lists')` | unique=`1` | patterns=`[]` | rel=`{'x': 2.3467, 'y': 6.2059, 'w': 0.2513, 'h': 1.3235}`
  - `Button(AutomationId='', Name='end-to-end encrypted')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 1.9045, 'y': 1283.1176, 'w': 0.8191, 'h': 0.6176}`
  - `Button(AutomationId='', Name='Resize the chat list panel')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 3.0653, 'y': 1.5294, 'w': 0.1709, 'h': 28.4706}`
  - `Button(AutomationId='', Name='Send document')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 5.3417, 'y': 14.6176, 'w': 0.6985, 'h': 2.9412}`
  - `Button(AutomationId='', Name='Add contact')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 6.1457, 'y': 14.6176, 'w': 0.5628, 'h': 2.9412}`
  - `Button(AutomationId='', Name='Ask Meta AI')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 6.8141, 'y': 14.6176, 'w': 0.5578, 'h': 2.9412}`
  - `MenuBar(AutomationId='MenuBar', Name='<redacted len=6>')` | unique=`1` | patterns=`[]` | rel=`{'x': 0.0452, 'y': 0.2647, 'w': 0.1407, 'h': 0.8235}`
  - `Button(AutomationId='', Name='Restore')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`
  - `Button(AutomationId='', Name='Maximize')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`
  - `Button(AutomationId='', Name='Close')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`

## S2
- **Windows**: `1` | **Lazy Check**: `{'t0': 183, 't2': 183, 't5': 183, 'grew': False}` | **Framework**: `WebView2/Chromium (FrameworkIds=['Chrome', 'Win32', 'XAML'])`
- **Tree JSON**: `C:\Users\adity\.gemini\antigravity\scratch\buggu\tools\_out\whatsapp_tree_S2.json`
### CANDIDATES
- **HWND `263074`** class=`WinUIDesktopWin32WindowClass` AUMID=`` nodes=`183` (truncated=`False`)
  - `Pane(AutomationId='', Name='')` | unique=`7` | patterns=`[]` | rel=`{'x': 0.0, 'y': 0.0, 'w': 9.6482, 'h': 30.0}`
  - `Pane(AutomationId='WebView', Name='')` | unique=`1` | patterns=`[]` | rel=`{'x': 0.0, 'y': 0.0, 'w': 9.6482, 'h': 30.0}`
  - `Pane(AutomationId='16', Name='Chrome Legacy Window')` | unique=`1` | patterns=`[]` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 9.6482, 'h': 30.0}`
  - `Button(AutomationId='', Name='Chats')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 1.9118, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Calls')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 3.7059, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Status')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 5.4706, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Channels')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 7.2647, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Communities')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 9.0294, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Meta AI')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 11.7059, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Media')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 26.1765, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='You')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 27.9706, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Menu')` | unique=`1` | patterns=`[]` | rel=`{'x': 2.3216, 'y': 2.0, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='New chat')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 2.6533, 'y': 2.0, 'w': 0.2814, 'h': 1.6471}`
  - `Edit(AutomationId='_r_d_', Name='Search or start a new chat')` | unique=`1` | patterns=`['Value', 'Text']` | rel=`{'x': 0.9146, 'y': 4.5882, 'w': 2.0201, 'h': 0.8529}` edit={'value_len': 0, 'equals_test': False}
  - `Button(AutomationId='all-filter', Name='All')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.5829, 'y': 6.2059, 'w': 0.3015, 'h': 1.3235}`
  - `Button(AutomationId='label_item_1', Name='Unread 171')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.9347, 'y': 6.2059, 'w': 0.6633, 'h': 1.3235}`
  - `Button(AutomationId='label_item_2', Name='Favourites')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 1.6482, 'y': 6.2059, 'w': 0.6482, 'h': 1.3235}`
  - `Button(AutomationId='additional-filters', Name='More lists')` | unique=`1` | patterns=`[]` | rel=`{'x': 2.3467, 'y': 6.2059, 'w': 0.2513, 'h': 1.3235}`
  - `Button(AutomationId='', Name='end-to-end encrypted')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 1.9045, 'y': 1283.1176, 'w': 0.8191, 'h': 0.6176}`
  - `Button(AutomationId='', Name='Resize the chat list panel')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 3.0653, 'y': 1.5294, 'w': 0.1709, 'h': 28.4706}`
  - `Button(AutomationId='', Name='Send document')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 5.3417, 'y': 14.6176, 'w': 0.6985, 'h': 2.9412}`
  - `Button(AutomationId='', Name='Add contact')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 6.1457, 'y': 14.6176, 'w': 0.5628, 'h': 2.9412}`
  - `Button(AutomationId='', Name='Ask Meta AI')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 6.8141, 'y': 14.6176, 'w': 0.5578, 'h': 2.9412}`
  - `MenuBar(AutomationId='MenuBar', Name='<redacted len=6>')` | unique=`1` | patterns=`[]` | rel=`{'x': 0.0452, 'y': 0.2647, 'w': 0.1407, 'h': 0.8235}`
  - `Button(AutomationId='', Name='Restore')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`
  - `Button(AutomationId='', Name='Maximize')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`
  - `Button(AutomationId='', Name='Close')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`

## S3
- **Windows**: `1` | **Lazy Check**: `{'t0': 183, 't2': 183, 't5': 183, 'grew': False}` | **Framework**: `WebView2/Chromium (FrameworkIds=['Chrome', 'Win32', 'XAML'])`
- **Tree JSON**: `C:\Users\adity\.gemini\antigravity\scratch\buggu\tools\_out\whatsapp_tree_S3.json`
### CANDIDATES
- **HWND `263074`** class=`WinUIDesktopWin32WindowClass` AUMID=`` nodes=`183` (truncated=`False`)
  - `Pane(AutomationId='', Name='')` | unique=`7` | patterns=`[]` | rel=`{'x': 0.0, 'y': 0.0, 'w': 9.6482, 'h': 30.0}`
  - `Pane(AutomationId='WebView', Name='')` | unique=`1` | patterns=`[]` | rel=`{'x': 0.0, 'y': 0.0, 'w': 9.6482, 'h': 30.0}`
  - `Pane(AutomationId='16', Name='Chrome Legacy Window')` | unique=`1` | patterns=`[]` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 9.6482, 'h': 30.0}`
  - `Button(AutomationId='', Name='Chats')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 1.9118, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Calls')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 3.7059, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Status')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 5.4706, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Channels')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 7.2647, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Communities')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 9.0294, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Meta AI')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 11.7059, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Media')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 26.1765, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='You')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 27.9706, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Menu')` | unique=`1` | patterns=`[]` | rel=`{'x': 2.3216, 'y': 2.0, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='New chat')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 2.6533, 'y': 2.0, 'w': 0.2814, 'h': 1.6471}`
  - `Edit(AutomationId='_r_d_', Name='Search or start a new chat')` | unique=`1` | patterns=`['Value', 'Text']` | rel=`{'x': 0.9146, 'y': 4.5882, 'w': 2.0201, 'h': 0.8529}` edit={'value_len': 0, 'equals_test': False}
  - `Button(AutomationId='all-filter', Name='All')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.5829, 'y': 6.2059, 'w': 0.3015, 'h': 1.3235}`
  - `Button(AutomationId='label_item_1', Name='Unread 171')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.9347, 'y': 6.2059, 'w': 0.6633, 'h': 1.3235}`
  - `Button(AutomationId='label_item_2', Name='Favourites')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 1.6482, 'y': 6.2059, 'w': 0.6482, 'h': 1.3235}`
  - `Button(AutomationId='additional-filters', Name='More lists')` | unique=`1` | patterns=`[]` | rel=`{'x': 2.3467, 'y': 6.2059, 'w': 0.2513, 'h': 1.3235}`
  - `Button(AutomationId='', Name='end-to-end encrypted')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 1.9045, 'y': 1283.1176, 'w': 0.8191, 'h': 0.6176}`
  - `Button(AutomationId='', Name='Resize the chat list panel')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 3.0653, 'y': 1.5294, 'w': 0.1709, 'h': 28.4706}`
  - `Button(AutomationId='', Name='Send document')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 5.3417, 'y': 14.6176, 'w': 0.6985, 'h': 2.9412}`
  - `Button(AutomationId='', Name='Add contact')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 6.1457, 'y': 14.6176, 'w': 0.5628, 'h': 2.9412}`
  - `Button(AutomationId='', Name='Ask Meta AI')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 6.8141, 'y': 14.6176, 'w': 0.5578, 'h': 2.9412}`
  - `MenuBar(AutomationId='MenuBar', Name='<redacted len=6>')` | unique=`1` | patterns=`[]` | rel=`{'x': 0.0452, 'y': 0.2647, 'w': 0.1407, 'h': 0.8235}`
  - `Button(AutomationId='', Name='Restore')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`
  - `Button(AutomationId='', Name='Maximize')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`
  - `Button(AutomationId='', Name='Close')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`

## S4
- **Windows**: `1` | **Lazy Check**: `{'t0': 183, 't2': 183, 't5': 183, 'grew': False}` | **Framework**: `WebView2/Chromium (FrameworkIds=['Chrome', 'Win32', 'XAML'])`
- **Tree JSON**: `C:\Users\adity\.gemini\antigravity\scratch\buggu\tools\_out\whatsapp_tree_S4.json`
### CANDIDATES
- **HWND `263074`** class=`WinUIDesktopWin32WindowClass` AUMID=`` nodes=`183` (truncated=`False`)
  - `Pane(AutomationId='', Name='')` | unique=`7` | patterns=`[]` | rel=`{'x': 0.0, 'y': 0.0, 'w': 9.6482, 'h': 30.0}`
  - `Pane(AutomationId='WebView', Name='')` | unique=`1` | patterns=`[]` | rel=`{'x': 0.0, 'y': 0.0, 'w': 9.6482, 'h': 30.0}`
  - `Pane(AutomationId='16', Name='Chrome Legacy Window')` | unique=`1` | patterns=`[]` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 9.6482, 'h': 30.0}`
  - `Button(AutomationId='', Name='Chats')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 1.9118, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Calls')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 3.7059, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Status')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 5.4706, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Channels')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 7.2647, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Communities')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 9.0294, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Meta AI')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 11.7059, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Media')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 26.1765, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='You')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.0804, 'y': 27.9706, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='Menu')` | unique=`1` | patterns=`[]` | rel=`{'x': 2.3216, 'y': 2.0, 'w': 0.2814, 'h': 1.6471}`
  - `Button(AutomationId='', Name='New chat')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 2.6533, 'y': 2.0, 'w': 0.2814, 'h': 1.6471}`
  - `Edit(AutomationId='_r_d_', Name='Search or start a new chat')` | unique=`1` | patterns=`['Value', 'Text']` | rel=`{'x': 0.9146, 'y': 4.5882, 'w': 2.0201, 'h': 0.8529}` edit={'value_len': 0, 'equals_test': False}
  - `Button(AutomationId='all-filter', Name='All')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.5829, 'y': 6.2059, 'w': 0.3015, 'h': 1.3235}`
  - `Button(AutomationId='label_item_1', Name='Unread 171')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 0.9347, 'y': 6.2059, 'w': 0.6633, 'h': 1.3235}`
  - `Button(AutomationId='label_item_2', Name='Favourites')` | unique=`1` | patterns=`['Toggle']` | rel=`{'x': 1.6482, 'y': 6.2059, 'w': 0.6482, 'h': 1.3235}`
  - `Button(AutomationId='additional-filters', Name='More lists')` | unique=`1` | patterns=`[]` | rel=`{'x': 2.3467, 'y': 6.2059, 'w': 0.2513, 'h': 1.3235}`
  - `Button(AutomationId='', Name='end-to-end encrypted')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 1.9045, 'y': 1283.1176, 'w': 0.8191, 'h': 0.6176}`
  - `Button(AutomationId='', Name='Resize the chat list panel')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 3.0653, 'y': 1.5294, 'w': 0.1709, 'h': 28.4706}`
  - `Button(AutomationId='', Name='Send document')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 5.3417, 'y': 14.6176, 'w': 0.6985, 'h': 2.9412}`
  - `Button(AutomationId='', Name='Add contact')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 6.1457, 'y': 14.6176, 'w': 0.5628, 'h': 2.9412}`
  - `Button(AutomationId='', Name='Ask Meta AI')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 6.8141, 'y': 14.6176, 'w': 0.5578, 'h': 2.9412}`
  - `MenuBar(AutomationId='MenuBar', Name='<redacted len=6>')` | unique=`1` | patterns=`[]` | rel=`{'x': 0.0452, 'y': 0.2647, 'w': 0.1407, 'h': 0.8235}`
  - `Button(AutomationId='', Name='Restore')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`
  - `Button(AutomationId='', Name='Maximize')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`
  - `Button(AutomationId='', Name='Close')` | unique=`1` | patterns=`['Invoke']` | rel=`{'x': 160.804, 'y': 941.1765, 'w': 0.0, 'h': 0.0}`

## VERDICT
- **Framework**: `WebView2/Chromium (FrameworkIds=['Chrome', 'Win32', 'XAML'])`
- **Lazy Tree**: `{'t0': 183, 't2': 183, 't5': 183, 'grew': False}`
- **Voice Call candidates (S2)**: `0` (`[]`)
- **Video Call candidates (S2)**: `0` (`[]`)
- **Message Edit Value pattern (S3)**: `[{'value_len': 0, 'equals_test': False}]`
- **Send Button exposed after typing 'test' (S3)**: `1` (`["Button(AutomationId='', Name='Send document')"]`)
- **Call window controls (S4)**: `Captured`

## STUCK/UNKNOWN
- Review `CANDIDATES` in `S2`/`S3` above if any icon-only button has empty `Name` and `AutomationId`.
