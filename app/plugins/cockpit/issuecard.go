package cockpit

import (
	"encoding/json"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// issueReport 是 hiro report bundle 的结果（设计 2026-12-04「整理错误信息」）。
type issueReport struct {
	Zip          string `json:"zip"`
	Frames       int    `json:"frames"`
	IssueTitle   string `json:"issue_title"`
	IssueBody    string `json:"issue_body"`
	IssueURL     string `json:"issue_url"`
	GroupMessage string `json:"group_message"`
	PrivacyNote  string `json:"privacy_note"`
}

// issueCard 画「错误信息已整理好」：材料包在哪、去 GitHub 提交、复制 issue 正文 / 群消息。程序不上传，玩家自己交。
func (s *state) issueCard(c *ui.Context, h plugin.Host, card plugin.Card) {
	var r issueReport
	b, err := json.Marshal(card["data"])
	if err != nil || json.Unmarshal(b, &r) != nil || r.Zip == "" {
		return
	}
	kit.Card(c).MaxWidth(620).Children(func() {
		ui.Text(c, "错误信息已整理好").FontSize(kit.FSmall).FontWeight(650).TextColor(kit.Ink)
		kit.Note(c, "材料包："+r.Zip)
		ui.Row(c).Gap(kit.S2).Wrap().AlignItems(ui.Center).Children(func() {
			if r.IssueURL != "" {
				ui.Link(c, "去 GitHub 提交", r.IssueURL).FontSize(kit.FNote).TextColor(kit.BrandInk).Tooltip("在浏览器里打开预填好的新建 issue，把材料包拖进去")
			}
			copyBtn := func(key, label, text string) {
				if s.copied == key+r.Zip {
					label = "已复制"
				}
				if kit.Ghost(c, label).Key(key).Clicked() {
					c.WriteClipboard(text)
					s.copied = key + r.Zip
					c.Announce("已复制")
				}
			}
			copyBtn("copy-issue", "复制 issue 正文", r.IssueTitle+"\n\n"+r.IssueBody)
			copyBtn("copy-group", "复制为群消息", r.GroupMessage)
		})
		if r.PrivacyNote != "" {
			kit.Note(c, r.PrivacyNote)
		}
	})
}
