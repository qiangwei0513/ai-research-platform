CREATE TABLE IF NOT EXISTS task_plan_reviews (
  task_id CHAR(32) CHARACTER SET ascii PRIMARY KEY,
  original JSON NULL,
  approved JSON NULL,
  version BIGINT NOT NULL DEFAULT 0,
  decision VARCHAR(16) NOT NULL DEFAULT '',
  reviewer CHAR(32) CHARACTER SET ascii NULL,
  decided_at DATETIME(6) NULL,
  planner_runs JSON NULL,
  planner_messages JSON NULL,
  FOREIGN KEY (task_id) REFERENCES tasks(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS report_messages (
  task_id CHAR(32) CHARACTER SET ascii PRIMARY KEY,
  messages JSON NOT NULL,
  FOREIGN KEY (task_id) REFERENCES tasks(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
