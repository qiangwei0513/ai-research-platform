package handler

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/qiangwei0513/ai-research-platform/backend/internal/model"
	"github.com/qiangwei0513/ai-research-platform/backend/internal/repository"
)

func (a *Accounts) GetReview(c *gin.Context) {
	ctx, cancel := context.WithTimeout(c.Request.Context(), 5*time.Second)
	defer cancel()
	r, err := a.Tasks.Store.PlanReview(ctx, UserID(c), c.Param("id"))
	if err != nil {
		taskError(c, err)
		return
	}
	c.JSON(200, r)
}
func (a *Accounts) ApproveReview(c *gin.Context) {
	var input struct {
		Version int64             `json:"version"`
		Plan    *model.SearchPlan `json:"plan"`
	}
	d := json.NewDecoder(http.MaxBytesReader(c.Writer, c.Request.Body, 64*1024))
	d.DisallowUnknownFields()
	if d.Decode(&input) != nil || d.Decode(new(any)) != io.EOF || input.Version < 1 {
		c.JSON(400, gin.H{"error": "请提交计划版本和有效的研究计划"})
		return
	}
	if err := input.Plan.Normalize(); err != nil {
		c.JSON(400, gin.H{"error": err.Error()})
		return
	}
	ctx, cancel := context.WithTimeout(c.Request.Context(), 5*time.Second)
	defer cancel()
	t, err := a.Tasks.Store.ApprovePlan(ctx, UserID(c), c.Param("id"), input.Version, input.Plan)
	if errors.Is(err, repository.ErrConflict) {
		c.JSON(409, gin.H{"error": "计划已处理、已过期或版本过旧，请刷新任务后查看"})
		return
	}
	if err != nil {
		taskError(c, err)
		return
	}
	a.Tasks.CacheTask(ctx, t)
	c.JSON(200, t)
}
