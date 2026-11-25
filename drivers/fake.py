"""A driver with no network: it will walk a run through its states on a timer and yield a
canned result. It powers local development and the tests (start, sync and cancel arrive in
milestones 5 and 6)."""

from .base import ArtifactSource, Run, Started, Status, Strategy, register_driver


class FakeDriver:
    key = "fake"
    capabilities = frozenset({"steps", "cancel"})
    config_keys: dict[str, bool] = {}
    needs_connection = False

    def validate(self, strategy: Strategy) -> None:
        return None

    def start(self, run: Run, inputs: dict[str, str]) -> Started:
        raise NotImplementedError("Arrives in milestone 5.")

    def sync(self, run: Run) -> Status:
        raise NotImplementedError("Arrives in milestone 6.")

    def cancel(self, run: Run) -> None:
        raise NotImplementedError("Arrives in milestone 6.")

    def artifacts(self, run: Run) -> ArtifactSource:
        raise NotImplementedError("Arrives in milestone 7.")


register_driver(FakeDriver())
