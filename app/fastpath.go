package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"time"
)

// 界面每 1–2 秒查一次任务状态和事件。走命令行要起一个 Python 进程（几十 MB），一直开着程序就一直在起，
// 会给内存本来就紧的机器加压（2026-11-18 两次崩溃都是 WebKit 要不到内存）。这两条只读命令改成直接问 hiro 服务：
// 读 HIRO_HOME/service.json 的端口和令牌，POST 本机端口。服务没在跑、连不上时退回命令行（命令行会拉起服务）。

var fastClient = &http.Client{Timeout: 5 * time.Second}

type serviceInfo struct {
	Port  int    `json:"port"`
	Token string `json:"token"`
}

// fastPath：能直接问服务的命令 → 接口路径和请求体；不能的返回 ok=false。
func fastPath(args []string) (string, map[string]any, bool) {
	if len(args) < 2 || args[0] != "run" {
		return "", nil, false
	}
	switch args[1] {
	case "status":
		return "status", map[string]any{}, len(args) == 2
	case "events":
		body := map[string]any{}
		for i := 2; i < len(args); i++ {
			switch args[i] {
			case "--job":
				if i+1 >= len(args) {
					return "", nil, false
				}
				body["job"] = args[i+1]
				i++
			case "--since":
				if i+1 >= len(args) {
					return "", nil, false
				}
				n, err := strconv.Atoi(args[i+1])
				if err != nil {
					return "", nil, false
				}
				body["since"] = n
				i++
			default: // --follow 等：走命令行
				return "", nil, false
			}
		}
		return "events", body, true
	}
	return "", nil, false
}

func (h *Hiro) tryService(ctx context.Context, args []string) (Result, bool) {
	path, body, ok := fastPath(args)
	if !ok {
		return Result{}, false
	}
	return postService(ctx, path, body)
}

func postService(ctx context.Context, path string, body map[string]any) (Result, bool) {
	req := serviceRequest(ctx, path, body)
	if req == nil {
		return Result{}, false
	}
	resp, err := fastClient.Do(req)
	if err != nil {
		return Result{}, false
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return Result{}, false
	}
	var r Result
	if json.NewDecoder(resp.Body).Decode(&r) != nil {
		return Result{}, false
	}
	if !r.OK {
		r.Exit = 1
	}
	return r, true
}

func serviceRequest(ctx context.Context, path string, body map[string]any) *http.Request {
	raw, err := os.ReadFile(filepath.Join(HiroHome(), "service.json"))
	if err != nil {
		return nil
	}
	var info serviceInfo
	if json.Unmarshal(raw, &info) != nil || info.Port == 0 || info.Token == "" {
		return nil
	}
	b, _ := json.Marshal(body)
	req, err := http.NewRequestWithContext(ctx, "POST", fmt.Sprintf("http://127.0.0.1:%d/%s", info.Port, path), bytes.NewReader(b))
	if err != nil {
		return nil
	}
	req.Header.Set("X-Hiro-Token", info.Token)
	req.Header.Set("Content-Type", "application/json")
	return req
}

// syncUINet 同步后台服务的 UINet 常驻状态；start=true 时若服务未启动会先拉起。
func (h *Hiro) syncUINet(start bool) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	if h.upgrading.Load() {
		return
	}
	if _, ok := postService(ctx, "exam/uinet/sync", map[string]any{}); !ok && start {
		if h.Call(ctx, []string{"run", "status"}).OK {
			postService(ctx, "exam/uinet/sync", map[string]any{})
		}
	}
}

// shutdownService 让 hiro 后台服务停下（正在跑的任务先停，培育不放弃）：直接 POST /shutdown，不起 python。
// 关窗口时调用（11-25 用户：点 ✕ 后后台服务还在，下次开助手连上的还是它；要关窗口就整个关掉）。没在跑就什么都不做。
func shutdownService(timeout time.Duration) {
	raw, err := os.ReadFile(filepath.Join(HiroHome(), "service.json"))
	if err != nil {
		return
	}
	var info serviceInfo
	if json.Unmarshal(raw, &info) != nil || info.Port == 0 || info.Token == "" {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, "POST", fmt.Sprintf("http://127.0.0.1:%d/shutdown", info.Port), bytes.NewReader([]byte("{}")))
	if err != nil {
		return
	}
	req.Header.Set("X-Hiro-Token", info.Token)
	req.Header.Set("Content-Type", "application/json")
	if resp, err := http.DefaultClient.Do(req); err == nil {
		resp.Body.Close()
	}
}
