package model

import (
	"encoding/json"
	"errors"
	"strings"
	"time"
	"unicode/utf8"

	"golang.org/x/text/cases"
)

const AwaitingReview = "awaiting_review"

type SearchItem struct {
	Query  string `json:"query"`
	Reason string `json:"reason"`
}
type SearchPlan struct {
	Goal     string       `json:"goal"`
	Searches []SearchItem `json:"searches"`
}

func (p *SearchPlan) Normalize() error {
	if p == nil {
		return errors.New("计划不能为空")
	}
	p.Goal = strings.TrimSpace(p.Goal)
	if p.Goal == "" || utf8.RuneCountInString(p.Goal) > 2000 {
		return errors.New("研究目标应为 1～2000 字符")
	}
	if len(p.Searches) < 2 || len(p.Searches) > 3 {
		return errors.New("计划需包含 2～3 个子问题")
	}
	seen := map[string]bool{}
	for i := range p.Searches {
		s := &p.Searches[i]
		s.Query = strings.TrimSpace(s.Query)
		s.Reason = strings.TrimSpace(s.Reason)
		k := cases.Fold().String(s.Query)
		if s.Query == "" || s.Reason == "" || utf8.RuneCountInString(s.Query) > 500 || utf8.RuneCountInString(s.Reason) > 1000 {
			return errors.New("搜索词与理由不能为空，最长分别为 500 和 1000 字符")
		}
		if seen[k] {
			return errors.New("搜索词不能重复")
		}
		seen[k] = true
	}
	return nil
}

type PlanReview struct {
	Status    string            `json:"status"`
	Version   int64             `json:"version"`
	Original  *SearchPlan       `json:"original,omitempty"`
	Approved  *SearchPlan       `json:"approved,omitempty"`
	Decision  string            `json:"decision,omitempty"`
	DecidedAt *time.Time        `json:"decided_at,omitempty"`
	Reviewer  string            `json:"reviewer,omitempty"`
	Messages  []json.RawMessage `json:"messages,omitempty"`
}
