; 初星助手自己的安装脚本片段（mygo.json 的 windows.installerInclude）。文件要带 UTF-8 BOM：NSIS 读没 BOM 的脚本按本机 ANSI 码页，中文会乱。
;
; N23（G3 第 2 轮 11-26）：初星助手用「以管理员身份重新打开」（#140）后，普通权限的安装 / 卸载程序看不到它的路径、也关不掉它，
; mygo 的 CloseApp 当成没在运行：卸载照样报「卸载成功」，删了 Uninstall.exe 却留下被锁的 初星助手.exe，什么也不提示。
; 这里在一开始先走一遍 CloseApp（普通权限打开的照旧问「要不要关掉」），之后 exe 还被占着，就请用户自己关掉再来，并且什么都不动。

!macro HiroEnsureClosed UN WHAT
  Push "$INSTDIR"
  Call ${UN}CloseApp
  ; 标签在每个函数里只出现一次（这个宏在隐藏 Section、un.onInit 里各插一次），不会重名
  IfFileExists "$INSTDIR\初星助手.exe" 0 hiro_closed
  ClearErrors
  FileOpen $0 "$INSTDIR\初星助手.exe" a ; 正在运行的 exe 打不开写，打开失败就是还在跑
  IfErrors hiro_locked
  FileClose $0
  Goto hiro_closed
  hiro_locked:
  MessageBox MB_OK|MB_ICONSTOP "初星助手还开着，${WHAT}程序关不掉它（多半是用「以管理员身份重新打开」打开的）。$\r$\n$\r$\n请先关掉初星助手的窗口（任务栏上右键 → 关闭窗口），再运行${WHAT}。" /SD IDOK
  Abort
  hiro_closed:
!macroend

; 安装（含升级覆盖）：等目录页选定位置后、写文件前，对最终的 $INSTDIR 查（#151 review：不在 .onInit 里查缺省目录）。
; 这个片段在 mygo 主 Section 之前被包含，隐藏 Section（名字以 - 开头）按顺序先跑
Section "-HiroEnsureClosed"
  !insertmacro HiroEnsureClosed "" "安装"
SectionEnd

; 卸载：mygo 没有卸载开头的钩子，这里自己定义 un.onInit（mygo 的脚本里没有这个函数）
Function un.onInit
  !insertmacro HiroEnsureClosed "un." "卸载"
FunctionEnd

; 卸载时问要不要保留数据（设计稿 docs/ryugi/specs/2026-12-07-data-dir-setting-design.md 2.3）：Windows 新装的数据目录缺省是
; 安装目录下的 data，mygo 的卸载最后 RMDir /r "$INSTDIR" 会把它一起删掉。这里在那之前问：保留就挪到安装目录旁边的
; 「<安装目录>-数据」（重名加 -2、-3…），并把指向文件 %APPDATA%\hiro-console\location.json 改过去，重新安装后接着用。
; 静默卸载（/S）缺省保留。挪不出来（文件被占用）就停下不卸载：数据不能跟着 RMDir 走。
; 指向文件用 UTF-16LE 带 BOM 写：FileWrite 会转成本机 ANSI，中文路径会坏；初星助手和 hiro 命令行两边都认这种编码。
; 数据目录不在安装目录里（老位置 %APPDATA%\hiro-console、或在设置里换过）：什么都不问，不碰数据。

; un.HiroSlashes：栈顶的路径 → 反斜杠换成正斜杠（指向文件里一律正斜杠，JSON 里不用转义）
Function un.HiroSlashes
  Exch $0
  Push $1
  Push $2
  Push $3
  StrCpy $1 ""
  StrCpy $3 0
  hiro_slash_loop:
    StrCpy $2 $0 1 $3
    StrCmp $2 "" hiro_slash_done
    StrCmp $2 "\" 0 +2
      StrCpy $2 "/"
    StrCpy $1 "$1$2"
    IntOp $3 $3 + 1
    Goto hiro_slash_loop
  hiro_slash_done:
  StrCpy $0 $1
  Pop $3
  Pop $2
  Pop $1
  Exch $0
FunctionEnd

!macro customUnInstall
  IfFileExists "$INSTDIR\data\*.*" 0 hiro_keep_done
  ; 不再用的旧数据（设置里改过数据目录，初星助手在旧目录写了「已搬走.txt」，app/sethome.go）：换一句问法，讲清正在用的数据在别处、卸载不动它；
  ; 保留也只挪出来，不改指向文件，免得重装后读到这份旧的、真正在用的那份没人指（终审 Important 3，CodeRabbit #500）
  StrCpy $R4 0
  IfFileExists "$INSTDIR\data\已搬走.txt" 0 +2
    StrCpy $R4 1
  StrCmp $R4 1 hiro_ask_old
  MessageBox MB_YESNO|MB_ICONQUESTION "要保留初星助手的数据吗？$\r$\n$\r$\n资料库、对局记录、截图和设置都在：$\r$\n$INSTDIR\data$\r$\n$\r$\n选「是」：挪到 $INSTDIR-数据，以后重新安装会接着用。$\r$\n选「否」：和程序一起删掉，不能恢复。" /SD IDYES IDNO hiro_keep_done
  Goto hiro_keep_start
  hiro_ask_old:
  MessageBox MB_YESNO|MB_ICONQUESTION "$INSTDIR\data 是改数据目录之前的旧数据，初星助手已经不用它了。正在用的数据在别的文件夹，卸载不会动它。$\r$\n$\r$\n要保留这份旧数据吗？$\r$\n$\r$\n选「是」：挪到 $INSTDIR-数据。重新安装后不会自动用它，要用时在「存储空间 · 数据目录」里选它。$\r$\n选「否」：删掉这份旧数据，不能恢复。" /SD IDYES IDNO hiro_keep_done
  hiro_keep_start:
  StrCpy $R0 "$INSTDIR-数据"
  StrCpy $R1 1
  hiro_keep_name:
    IfFileExists "$R0\*.*" 0 hiro_keep_move
    IntOp $R1 $R1 + 1
    StrCpy $R0 "$INSTDIR-数据-$R1"
    IntCmp $R1 20 hiro_keep_name hiro_keep_name hiro_keep_fail
  hiro_keep_move:
  ClearErrors
  Rename "$INSTDIR\data" "$R0"
  IfErrors hiro_keep_fail
  StrCmp $R4 1 hiro_keep_noted
  Push $R0
  Call un.HiroSlashes
  Pop $R2
  CreateDirectory "$APPDATA\hiro-console"
  ClearErrors
  FileOpen $R3 "$APPDATA\hiro-console\location.json" w
  IfErrors hiro_keep_noted
  FileWriteUTF16LE /BOM $R3 '{"home":"$R2"}'
  FileClose $R3
  hiro_keep_noted:
  DetailPrint "初星助手的数据保留在 $R0"
  Goto hiro_keep_done
  hiro_keep_fail:
  MessageBox MB_OK|MB_ICONSTOP "初星助手的数据没能挪出来（可能有文件正被占用），这次不卸载：程序和数据都还在 $INSTDIR。$\r$\n$\r$\n请关掉初星助手和游戏后，再运行一次卸载。" /SD IDOK
  Abort
  hiro_keep_done:
!macroend
