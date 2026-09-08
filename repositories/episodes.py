"""Episode storage access kept independent from the Gradio shell."""

from __future__ import annotations

from typing import Any


class EpisodeRepository:
    """Small adapter around the durable episode functions in ``drama_studio``.

    The adapter deliberately receives the core module instead of importing it;
    this keeps the persistence boundary free of UI imports and lets tests and a
    future desktop shell provide the same tested core contract.
    """

    def __init__(self, core: Any):
        self.core = core

    def path(self, value: str | Any):
        path = self.core.resolve_project(value)
        if not path.is_relative_to(self.core.EPISODES_ROOT.resolve()):
            raise ValueError("Choose an episode in this studio.")
        return path

    def load(self, value: str | Any):
        path = self.path(value)
        return path, self.core.load_episode(path)[1]

    def choices(self) -> list[tuple[str, str]]:
        return [
            (self.core.load_episode(path)[1]["metadata"]["title"], path.name)
            for path in sorted(self.core.EPISODES_ROOT.glob("*"))
            if (path / "episode.json").exists()
        ]

    def status(self, value: str | Any) -> str:
        if not value:
            return "Create an episode to begin."
        _, episode = self.load(value)
        shots = sorted(episode["shots"], key=lambda shot: shot["order"])
        rendered = sum(shot.get("status") == "rendered" for shot in shots)
        seconds = sum(shot.get("frames", 0) for shot in shots) / episode["workflow"]["fps"]
        return (
            f"{episode['metadata']['title']} ready · {len(shots)} shots · "
            f"{rendered}/{len(shots)} rendered · {seconds:.1f}s planned cut."
        )
