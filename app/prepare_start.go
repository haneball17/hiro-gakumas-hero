package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"time"
)

// 算法预检最多 60 秒，额外留出读取编成和生成待确认记录的时间。
var prepareStartClient = &http.Client{Timeout: 75 * time.Second}

func prepareStartViaService(ctx context.Context, args []string, onPending func(Pending)) (Result, bool) {
	if len(args) < 2 || args[0] != "run" || args[1] != "start" ||
		os.Getenv("HIRO_CLI") != "" || os.Getenv("HIRO_AGENT_SANDBOX") != "" {
		return Result{}, false
	}
	body := map[string]any{"args": args[2:]}
	if onPending != nil {
		body["preview"] = true
	}
	req := serviceRequest(ctx, "run/prepare-start", body)
	if req == nil {
		return Result{}, false
	}
	resp, err := prepareStartClient.Do(req)
	if err != nil {
		return prepareStartFailure(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return Result{}, false
	}
	dec := json.NewDecoder(resp.Body)
	shown := false
	for {
		var r Result
		if err := dec.Decode(&r); err != nil {
			if r, ok := prepareStartFailure(err); ok {
				return r, true
			}
			if shown {
				return Result{Exit: 1, Error: &CliError{Code: "prepare_start_interrupted", Message: "后台开局检查中断，请取消后重试"}}, true
			}
			return Result{}, false
		}
		if onPending != nil && showPendingFrame(r, onPending) {
			shown = true
			continue
		}
		decodePending(&r)
		if r.OK && r.Pending != nil && r.Pending.ID != "" || !r.OK && r.Error != nil {
			return r, true
		}
		return Result{}, false
	}
}

func showPendingFrame(frame Result, onPending func(Pending)) bool {
	var data struct {
		Pending  *Pending `json:"pending"`
		Checking bool     `json:"exam_check_pending"`
	}
	if frame.Decode(&data) == nil && data.Checking && data.Pending != nil {
		onPending(*data.Pending)
		return true
	}
	return false
}

func prepareStartFailure(err error) (Result, bool) {
	if errors.Is(err, context.DeadlineExceeded) {
		// 服务可能仍在准备或已写盘，不能让 CLI 再生成一份待确认记录。
		return Result{Exit: 1, Error: &CliError{Code: "prepare_start_timeout", Message: "后台准备开局超时，请稍后重试"}}, true
	}
	return Result{}, false
}
