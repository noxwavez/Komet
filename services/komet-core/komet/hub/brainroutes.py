"""The Brain of a project at the gateway: the person's own ways to read, write, correct, lock and delete its pages
(komet/hub/brain.py). Every route looks the project up among the signed-in account's own first, and each change comes
from the page or the terminal of the person: there is none for the agent."""
from __future__ import annotations

import asyncio

from fastapi import Request

from .brain import BLOCK, KINDS, PAGES, TEXT, TITLE, BrainRefused


def add_brain(hub, *, store, conversations, words, learner, account_of, body_of, refuse, answer) -> None:
    async def mine(request: Request, project: str, *, change: bool):
        account = await account_of(request, change=change)
        row = await asyncio.to_thread(conversations.project, account.id, project)
        if row is None:
            raise refuse(404, "No such project.")
        return account, row

    def stands(project: str) -> dict[str, str]:
        """Up to where each conversation of the project was said until now."""
        last = words.last() if words is not None else {}
        return {one: last[one] for one, _, whose in conversations.in_projects() if whose == project and one in last}

    def shown(account, row, words_sought=None) -> dict:
        project, state = row["id"], store.state(account.id, row["id"])
        pages, orphans = store.pages(account.id, project), set(store.orphans(account.id, project))
        titles = {one: (conversations.owned(account.id, one) or {}).get("title", "") for one in {page["conversation"] for page in pages} if one}
        for page in pages:
            page["orphan"] = page["id"] in orphans
            page["from"] = titles.get(page["conversation"], "")
            page["conversation"] = page["conversation"] if page["from"] else None
            del page["origins"], page["kept"]
        if words_sought:
            found = store.find(account.id, project, words_sought)
            pages = sorted((page for page in pages if page["id"] in found), key=lambda page: found.index(page["id"]))
        return {"on": state["on"], "looked": state["looked"], "said": state["said"], "doing": learner.doing(project) if learner is not None else "",
                "learns": learner is not None and not row["archived"], "kinds": KINDS, "pages": pages, "most": PAGES, "title": TITLE, "text": TEXT,
                "given": len(store.block(account.id, project)), "room": BLOCK}

    @hub.get("/api/projects/{project}/brain")
    async def read_brain(project: str, request: Request):
        account, row = await mine(request, project, change=False)
        return answer(200, await asyncio.to_thread(shown, account, row, request.query_params.get("q")))

    @hub.put("/api/projects/{project}/brain")
    async def turn_brain(project: str, request: Request):
        """On or off for this project. Off, the pages stay; nothing is learned and no conversation is given any."""
        account, row = await mine(request, project, change=True)
        on = (await body_of(request)).get("on")
        if learner is not None:
            learner.make_way(project)
        try:
            await asyncio.to_thread(lambda: store.turn(account.id, project, on, stands(project)))
        except BrainRefused as exc:
            raise refuse(400, str(exc)) from None
        return answer(200, await asyncio.to_thread(shown, account, row))

    @hub.delete("/api/projects/{project}/brain")
    async def forget_brain(project: str, request: Request):
        """Every page and all they said before. What was said until now is not read again."""
        account, _ = await mine(request, project, change=True)
        if learner is not None:
            learner.make_way(project)
        return answer(200, {"removed": await asyncio.to_thread(lambda: store.forget(account.id, project, stands(project)))})

    @hub.post("/api/projects/{project}/brain/update")
    async def update_brain(project: str, request: Request):
        """Read now what was said since the last time, as soon as no turn is under way; with {"again": true} everything that was said."""
        account, row = await mine(request, project, change=True)
        if learner is None or row["archived"] or not (await asyncio.to_thread(store.state, account.id, project))["on"]:
            raise refuse(409, "This project's Brain does not learn: it is off or the project is archived.")
        if (await body_of(request)).get("again") is True:
            await asyncio.to_thread(lambda: store.unlearn([one for one, _, where in conversations.in_projects() if where == project]))
        learner.want(account.id, project)
        return answer(202, {"doing": learner.doing(project)})

    @hub.post("/api/projects/{project}/brain/pages")
    async def write_page(project: str, request: Request):
        account, _ = await mine(request, project, change=True)
        data = await body_of(request)
        try:
            return answer(201, {"id": await asyncio.to_thread(store.write, account.id, project, data.get("kind"), data.get("title"), data.get("text"))})
        except BrainRefused as exc:
            raise refuse(400, str(exc)) from None

    @hub.post("/api/projects/{project}/brain/orphans")
    async def settle_orphans(project: str, request: Request):
        """The pages whose conversations are all deleted: `keep` them or delete them. Which they are is looked up here."""
        account, _ = await mine(request, project, change=True)
        keep = (await body_of(request)).get("keep")
        if not isinstance(keep, bool):
            raise refuse(400, "Say whether they are kept.")
        if learner is not None:
            learner.make_way(project)

        def settle() -> int:
            pages = store.orphans(account.id, project)
            if keep:
                store.keep(account.id, project, pages)
            else:
                for page in pages:
                    store.delete(account.id, project, page)
            return len(pages)
        return answer(200, {"pages": await asyncio.to_thread(settle), "kept": keep})

    @hub.put("/api/projects/{project}/brain/pages/{page}")
    async def change_page(project: str, page: int, request: Request):
        account, _ = await mine(request, project, change=True)
        data = await body_of(request)
        try:
            done = await asyncio.to_thread(lambda: store.change(account.id, project, page, kind=data.get("kind"), title=data.get("title"),
                                                                text=data.get("text"), locked=data.get("locked")))
        except BrainRefused as exc:
            raise refuse(400, str(exc)) from None
        if not done:
            raise refuse(404, "No such page.")
        return answer(200, {"changed": True})

    @hub.delete("/api/projects/{project}/brain/pages/{page}")
    async def delete_page(project: str, page: int, request: Request):
        account, _ = await mine(request, project, change=True)
        if not await asyncio.to_thread(store.delete, account.id, project, page):
            raise refuse(404, "No such page.")
        return answer(200, {"removed": True})
