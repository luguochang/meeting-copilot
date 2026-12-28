"""Local workbench endpoints for confirmed project archives and read-only briefings."""

from ipaddress import ip_address

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from ..knowledge_api import _cursor, _guard, _page
from ..local_api_auth import _origin_is_allowed


class _KnowledgeRoute(APIRoute):
    """Reject invalid approval fields without reflecting any submitted content."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def checked(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                field = str(exc.errors()[0]["loc"][-1])
                if field == "document_kind":
                    message = "请选择纪要、决策、待办、风险或会议文字。"
                elif field in {"limit", "offset"}:
                    message = "请使用 1 至 200 的分页条数和非负偏移量。"
                elif field == "project_id":
                    message = "请选择要归档到的项目。"
                else:
                    message = "请检查归档参数，确认开关只能使用布尔值。"
                raise HTTPException(422, detail={"code": "invalid_request", "message": message}) from None

        return checked


def _network_is_local(request):
    if request.client is None:
        return True
    try:
        peer = ip_address(request.client.host)
    except ValueError:
        # In-process ASGI transports may supply a symbolic client instead of a TCP address.
        return True
    return peer.is_loopback and request.url.hostname in {"localhost", "127.0.0.1", "::1"}


def require_local_workspace(request: Request):
    try:
        allowed = _network_is_local(request) and _origin_is_allowed(dict(request.headers))
        if len(request.headers.getlist("origin")) > 1:
            allowed = False
        if request.headers.get("origin"):
            allowed = allowed and request.headers["origin"].split(":", 1)[0] == request.url.scheme
    except ValueError:
        allowed = False
    if not allowed or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, detail={"code": "local_origin_required", "message": "请从本机言迹工作台访问项目资料。"})


def mount_knowledge_closure(ctx):
    from ..schemas.knowledge_archive import ArchiveRequest
    from ..services.knowledge_archive import archive_to_project
    from ..services.knowledge_closure import briefing, project_meetings

    router = APIRouter(tags=["knowledge"], route_class=_KnowledgeRoute, dependencies=[Depends(require_local_workspace)])

    def library():
        if ctx.knowledge_repository is None:
            raise HTTPException(503, detail={"code": "knowledge_storage_unavailable",
                                             "message": "项目资料需要启用本地 SQLite 存储。"})
        return ctx.knowledge_repository

    @router.get("/v2/knowledge/projects/{project_id}/meetings")
    @_guard
    def meetings(project_id: str, limit: int = Query(30, ge=1, le=200),
                 cursor: str | None = None, offset: int = Query(0, ge=0, le=2_147_483_647)):
        page = project_meetings(library(), project_id, limit=limit, offset=offset, cursor=_cursor(cursor))
        return _page(page)

    @router.get("/v2/knowledge/projects/{project_id}/briefing")
    @_guard
    def read_briefing(project_id: str):
        return briefing(library(), project_id)

    @router.post("/v2/meetings/{meeting_id}/archive-to-project")
    @_guard
    def archive(meeting_id: str, payload: ArchiveRequest):
        library()
        return archive_to_project(ctx, meeting_id, payload)

    ctx.app.include_router(router)
