"""In-app help and workflow guide."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..dependencies import current_user
from ..models import User
from ..templating import render

router = APIRouter()


@router.get("/help")
def help_page(request: Request, user: User = Depends(current_user)):
    return render(
        request,
        "help.html",
        {
            "page_title": "Help",
        },
    )
