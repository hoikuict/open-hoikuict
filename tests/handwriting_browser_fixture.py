"""Disposable loopback app for tools/test-handwriting-browser.cjs. EOF stops it."""

import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4


def main():
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sys.path.insert(0, str(root))
    os.environ.update(
        HOIKUICT_ENV="development",
        HOIKUICT_DATABASE_URL="sqlite://",
        HOIKUICT_CSRF_ENFORCE="1",
        HOIKUICT_COOKIE_SECURE="0",
        HOIKUICT_SECRET_KEY=uuid4().hex,
    )
    import uvicorn
    from fastapi import Depends, FastAPI, HTTPException, Request
    from fastapi.staticfiles import StaticFiles
    from sqlalchemy import event
    from sqlmodel import SQLModel, Session, create_engine

    from auth import CurrentUser, Role, StaffUser, get_current_staff_user
    from csrf import CsrfTokenMiddleware, verify_csrf
    from database import get_session
    from models import User
    from routers import document_reviews, handwriting
    from sidebar_preferences import MENU_IDS

    users = {
        "edit1": StaffUser(Role.CAN_EDIT, "架空職員 もり", uuid4()),
        "edit2": StaffUser(Role.CAN_EDIT, "架空職員 あおき", uuid4()),
        "admin": StaffUser(Role.ADMIN, "架空管理者", uuid4()),
    }
    app = FastAPI(dependencies=[Depends(verify_csrf)], docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(CsrfTokenMiddleware)
    app.include_router(handwriting.router)
    app.include_router(document_reviews.router)
    app.mount("/static", StaticFiles(directory=root / "static"), name="static")

    def actor(request: Request):
        user = users.get(request.headers.get("x-fixture-actor"))
        if not user:
            raise HTTPException(403)
        return user

    @app.get("/api/staff/sidebar-preferences")
    def menu(current_user: CurrentUser):
        visible = [key for key in MENU_IDS if key != "families" or current_user.is_admin]
        return {"user_id": current_user.staff_id, "version": 0, "custom": False,
                "hidden": [], "order": visible, "allowed_ids": visible}

    with TemporaryDirectory(prefix="handwriting-browser-") as tmp:
        document_reviews.UPLOAD_ROOT = Path(tmp) / "document_reviews"
        engine = create_engine("sqlite:///" + str(Path(tmp) / "test.db"),
                               connect_args={"check_same_thread": False})
        event.listen(engine, "connect", lambda db, _: db.execute("PRAGMA foreign_keys=ON"))

        def sessions():
            with Session(engine) as session:
                yield session

        app.dependency_overrides[get_session] = sessions
        app.dependency_overrides[get_current_staff_user] = actor
        try:
            SQLModel.metadata.create_all(engine)
            with Session(engine) as session:
                for key, user in users.items():
                    session.add(User(id=user.user_id, display_name=user.name,
                                     email=f"{key}@example.invalid", staff_role=user.role.value))
                session.commit()

            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                sock.listen()
                server = uvicorn.Server(uvicorn.Config(
                    app, proxy_headers=False, log_level="warning", access_log=False,
                ))

                def stop_on_eof():
                    sys.stdin.buffer.read()
                    server.should_exit = True

                Thread(target=stop_on_eof, daemon=True).start()
                print(f"http://127.0.0.1:{sock.getsockname()[1]}", flush=True)
                server.run(sockets=[sock])
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
