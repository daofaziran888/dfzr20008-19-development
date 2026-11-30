"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import business, fund_review, fund_review_alias, resource  # noqa: F401

# 经费核对单的正式路由和经费模块内的别名校验都含字符串编号，必须先于
# 通用资源路由注册，避免 /api/fund_use/{entry_id} 先做 int 校验。
ROUTERS = [fund_review, fund_review_alias, resource, business]
