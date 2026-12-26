package main

import (
	"os"
	"strings"
)

// elevateParams 是「以管理员身份重新打开」传给 ShellExecute 的参数串：--hiro-home（有自定义 HIRO_HOME 时）在前、--restart-service 在后
// （relaunchArgs，和应用内更新重启同一份）。N129（12-01 Windows 探索）：原来只带 --restart-service，UAC 起的新进程拿不到
// 父进程的环境变量，自定义了 HIRO_HOME（验收环境、探索环境）提权后会落回默认目录，读到另一套数据。
func elevateParams() string {
	args := append(relaunchArgs(), restartServiceFlag) // --hiro-home 放前面：即便解析顺序出问题，关旧服务时也已经是对的目录
	for i, a := range args {
		args[i] = windowsQuote(a)
	}
	return strings.Join(args, " ")
}

// windowsQuote 按 Windows 命令行（CommandLineToArgvW）的规则给一个参数加引号，同 syscall.EscapeArg（那个只在 Windows 上编译）：
// 没有空格 / 制表符 / 引号的原样返回；否则整体加双引号，引号和紧挨着引号（或结尾）的反斜杠加倍转义。
func windowsQuote(s string) string {
	if s == "" {
		return `""`
	}
	if !strings.ContainsAny(s, " \t\"") {
		return s
	}
	var b strings.Builder
	b.WriteByte('"')
	slashes := 0 // 还没写出去的连续反斜杠
	for i := 0; i < len(s); i++ {
		c := s[i]
		if c == '\\' {
			slashes++
			continue
		}
		if c == '"' {
			b.WriteString(strings.Repeat(`\`, slashes*2+1)) // 引号前的反斜杠加倍，再给引号本身一个
		} else {
			b.WriteString(strings.Repeat(`\`, slashes))
		}
		slashes = 0
		b.WriteByte(c)
	}
	b.WriteString(strings.Repeat(`\`, slashes*2)) // 结尾的反斜杠挨着收尾引号：加倍
	b.WriteByte('"')
	return b.String()
}

// applyLaunchArgs 处理启动参数。顺序要紧：--hiro-home 要先落到 HIRO_HOME，再遇到 --restart-service 才关旧服务，
// 否则 shutdownService 里的 HiroHome() 还是默认目录，自定义 HIRO_HOME 的旧服务关不掉、提权后仍被复用（N129）。
// 所以这里不看参数先后，参数过两遍：先设 HIRO_HOME，再按需 shutdown（旧窗口留下的普通权限服务，之后按需拉起本进程权限的）。
func applyLaunchArgs(args []string, shutdown func()) {
	for _, a := range args {
		if v, ok := strings.CutPrefix(a, hiroHomeFlag); ok && v != "" && offlineRevision == "" {
			_ = os.Setenv("HIRO_HOME", v) // 应用内更新重启时带过来的（appupdate.go relaunchArgs）
		}
	}
	for _, a := range args {
		if a == restartServiceFlag {
			shutdown()
			return
		}
	}
}
