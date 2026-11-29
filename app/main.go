// 初星助手（原名数字小广控制台）：桌面程序。界面是 mygo 原生 ui（设计稿 docs/ryugi/specs/2026-11-24-hiro-console-native-chat-first-design.md），
// 对话为主、页面都是插件；所有能力都经 Hiro 调工具层的 hiro 命令行。
package main

import (
	"context"
	"log"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/egoist/mygo"
	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/locales"
	"github.com/matto49/hiro-gakumas-hero/app/shell"
)

// AppName 是程序的显示名（窗口标题；mygo 配置的 name 要和它一致）。
// 内部标识 top.matto.hiro-console、数据目录 hiro-console、命令行 hiro 都不随改名变（设置和已存的 Key 不丢）。
var AppName = locales.AppTitle()

// restartServiceFlag：以管理员身份重新打开时带上（elevate_windows.go），启动时先关掉旧的后台服务。
const restartServiceFlag = "--restart-service"

func main() {
	fixPath()
	for _, a := range os.Args[1:] {
		if v, ok := strings.CutPrefix(a, hiroHomeFlag); ok && v != "" {
			_ = os.Setenv("HIRO_HOME", v) // 应用内更新重启时带过来的（appupdate.go relaunchArgs）
		}
		if a == restartServiceFlag {
			shutdownService(5 * time.Second) // 旧窗口留下的普通权限服务：关掉，之后按需拉起本进程权限的
		}
	}
	home := HiroHome()
	logToHome(home)
	hiro := &Hiro{}
	assistant := &Assistant{Home: home, Keys: fileKeys{Path: filepath.Join(home, "model-keys.json")}, Hiro: hiro}
	hiro.Env = assistant.jobEnv
	// 侧边面板里的网页视图（复盘页）读 HIRO_HOME 下的图：hiro://localhost/…
	mygo.Protocol.Handle("hiro", homeFiles(home, func(ctx context.Context, asset string) error {
		r := hiro.Call(ctx, []string{"catalog", "sprite", asset})
		if !r.OK {
			return context.Canceled
		}
		return nil
	}))

	// 外部插件的网页面板：hiroplug://localhost/<插件 id>/<文件>（只给已启用插件目录里的文件，带 CSP）
	web := &webPanels{}
	mygo.Protocol.Handle("hiroplug", pluginFilesFor(func(id string) string {
		if plugins == nil {
			return ""
		}
		return plugins.Dir(id)
	}, web.ownerOf))

	recoverSwap(home) // 上次「更新运行环境」做到一半就关了：先收拾好（G5）
	boot := &Bootstrap{Home: home, Hiro: hiro}
	mygo.App.WhenReady(func() {
		runner := &lateRunner{}
		app := buildApp(appDeps{Home: home, Call: hiro.Call, Hiro: hiro, Assistant: assistant, Bootstrap: boot, Run: runner, Web: web, Quit: mygo.App.Quit, Updater: &mygoUpdater{}})
		win := mygo.NewWindow(mygo.WindowOptions{
			Title:     AppName,
			Width:     1280,
			Height:    800,
			MinWidth:  960,
			MinHeight: 640,
			StateKey:  "main",
			Content:   ui.View(app.View),
		})
		web.setWindow(win)
		runner.set(shell.WindowRunner{Update: win.Update})
		app.StartPolling(make(chan struct{}))
	})
	mygo.App.OnQuit(func() {
		boot.StopUpgrade(30 * time.Second) // 正在更新运行环境：取消并等回滚做完，别留半截（G5）
		shutdownService(3 * time.Second)   // 关窗口 = 连后台服务一起关
	})
	if err := mygo.App.Run(); err != nil {
		log.Fatal(err)
	}
}
