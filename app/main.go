// 初星助手（原名数字小广控制台）：桌面程序。界面是 mygo 原生 ui（设计稿 docs/ryugi/specs/2026-11-24-hiro-console-native-chat-first-design.md），
// 对话为主、页面都是插件；所有能力都经 Hiro 调工具层的 hiro 命令行。
package main

import (
	"context"
	"log"
	"os"
	"path/filepath"
	"time"

	"github.com/egoist/mygo"
	"github.com/egoist/mygo/ui"

	agentdocs "github.com/matto49/hiro-gakumas-hero/app/agent"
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
	if offlineRevision != "" {
		if err := configureOffline(exeDir()); err != nil {
			log.Fatal(err)
		}
		if len(os.Args) == 2 && os.Args[1] == "--rc1-check" {
			home := HiroHome()
			a := &Assistant{Home: home, Keys: fileKeys{Path: filepath.Join(home, "model-keys.json")}}
			if a.Settings().Provider == "" {
				os.Exit(2)
			}
			return
		}
		handle, err := holdActiveVersion(exeDir())
		if err != nil {
			log.Fatal(err)
		}
		defer handle.Close()
	}
	applyLaunchArgs(os.Args[1:], func() { shutdownService(5 * time.Second) })
	home := HiroHome()
	// 定下来的数据目录写回环境：子进程（hiro 命令、后台服务、外部插件）、应用内更新 / 提权重开都按它走（设计 2026-12-07 2.1）
	_ = os.Setenv("HIRO_HOME", home)
	logToHome(home)
	// 应用内 agent 的 AGENTS.md 和 skills 写到 HIRO_HOME/agent/（hiro skill read、Claude / Codex 命令行从这里读；设计 2026-12-04）
	if err := agentdocs.Sync(home); err != nil {
		log.Printf("写 agent 说明失败：%v", err)
	}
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
		app := buildApp(appDeps{Home: home, Call: hiro.Call, PreviewStart: hiro.PreviewStart, Hiro: hiro, Assistant: assistant, Bootstrap: boot, Run: runner, Web: web, Quit: mygo.App.Quit, Updater: &mygoUpdater{}})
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
		if assistant.Settings().uinetResident() {
			go hiro.syncUINet(true)
		}
		// 外部插件的新版本：启动 1 分钟后查一次，之后一天最多一次（只查从 GitHub 装的，只提示不自动装）
		plugins.StartChecks(func() { win.Update(func() {}) })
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
