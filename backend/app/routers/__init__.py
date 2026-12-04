"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

交接补录专用路由先注册：它的 /api/handover/<字面量> 路径需要先于
资源路由的 /api/{module}/{entry_id} 匹配（FastAPI 路径参数不做路由级
int 过滤，后置注册会被动态路径抢先并返回 422）。
"""
from app.routers import handover, resource

ROUTERS = [handover, resource]
