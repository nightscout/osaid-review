"""Runs say which of their strategy's runners ran them. A run from before keeps its strategy's
one runner: "actions" when that dispatched a workflow (its driver config names one; the key the
shipped config gives that runner now), else "default" (a strategy with one way to run, written in
the shorthand)."""

from django.db import migrations, models


def name_runners(apps, schema_editor):
    TestRun = apps.get_model("runs", "TestRun")
    for run in TestRun.objects.filter(runner_key="").only("id", "strategy_snapshot"):
        snapshot = run.strategy_snapshot if isinstance(run.strategy_snapshot, dict) else {}
        config = snapshot.get("driver_config")
        dispatched = isinstance(config, dict) and "workflow" in config
        run.runner_key = "actions" if dispatched else "default"
        run.save(update_fields=["runner_key"])


class Migration(migrations.Migration):
    dependencies = [("runs", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="testrun",
            name="runner_key",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.RunPython(name_runners, migrations.RunPython.noop),
    ]
