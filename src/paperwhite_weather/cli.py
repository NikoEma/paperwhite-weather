"""Command-line interface: ``paperwhite render|skins|providers|version``."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import typer

from paperwhite_weather import __version__
from paperwhite_weather.config import Orientation, load_settings
from paperwhite_weather.providers import MockProvider, available_providers, get_provider
from paperwhite_weather.render import render_dashboard
from paperwhite_weather.service import DEFAULT_CONFIG, DEFAULT_HOST, DEFAULT_PORT, serve_forever
from paperwhite_weather.skins import available_skins

app = typer.Typer(
    help="Render an e-ink weather dashboard for a repurposed Kindle.",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback()
def _configure_logging(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show debug logging."),
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )


@app.command()
def render(
    config: Path = typer.Option(..., "--config", "-c", exists=True, dir_okay=False),
    output: Path = typer.Option(..., "--output", "-o", help="Where to write the PNG."),
    provider: str = typer.Option("mock", "--provider", "-p", help="Weather provider name."),
    skin: str | None = typer.Option(None, "--skin", "-s", help="Override display.skin."),
    orientation: str | None = typer.Option(
        None, "--orientation", help="Override display.orientation (landscape | portrait)."
    ),
    now: datetime | None = typer.Option(
        None,
        "--now",
        help="Timezone-aware ISO 8601 time for the clock (default: current time).",
        formats=["%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z"],
    ),
) -> None:
    """Fetch weather with PROVIDER and render one dashboard frame to OUTPUT."""
    settings = load_settings(config)
    overrides = {
        key: value
        for key, value in (("skin", skin), ("orientation", orientation))
        if value is not None
    }
    if overrides:
        # Re-validate so an unknown orientation fails the same way it would in the file.
        display = settings.display.model_validate(settings.display.model_dump() | overrides)
        settings = settings.model_copy(update={"display": display})
    # The mock provider takes the pinned time too, so a fixed --now gives a reproducible frame.
    source = MockProvider(now=now) if provider == MockProvider.name else get_provider(provider)
    weather = source.fetch(settings.location, settings.units)
    image = render_dashboard(weather, settings, now=now)
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output, format="PNG")
    width, height = image.size
    typer.echo(
        f"Rendered skin {settings.display.skin!r} ({settings.display.orientation}, "
        f"{width}x{height}) from {weather.source!r} data fetched at "
        f"{weather.fetched_at:%Y-%m-%d %H:%M} UTC -> {output}"
    )


@app.command()
def gallery(
    config: Path = typer.Option(
        DEFAULT_CONFIG, "--config", "-c", exists=True, dir_okay=False, envvar="PAPERWHITE_CONFIG"
    ),
    output_dir: Path = typer.Option(..., "--output-dir", "-o", help="Directory for the PNGs."),
    provider: str = typer.Option("mock", "--provider", "-p", help="Weather provider name."),
    now: datetime | None = typer.Option(
        None,
        "--now",
        help="Timezone-aware ISO 8601 time for the clock (default: current time).",
        formats=["%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z"],
    ),
) -> None:
    """Render every skin in both orientations to OUTPUT_DIR as <skin>-<orientation>.png."""
    settings = load_settings(config)
    source = MockProvider(now=now) if provider == MockProvider.name else get_provider(provider)
    weather = source.fetch(settings.location, settings.units)
    output_dir.mkdir(parents=True, exist_ok=True)
    orientations: tuple[Orientation, ...] = ("landscape", "portrait")
    for skin in available_skins():
        for orientation in orientations:
            display = settings.display.model_copy(update={"skin": skin, "orientation": orientation})
            image = render_dashboard(
                weather, settings.model_copy(update={"display": display}), now=now
            )
            path = output_dir / f"{skin}-{orientation}.png"
            image.save(path, format="PNG")
            typer.echo(str(path))


@app.command()
def frames(
    config: Path = typer.Option(..., "--config", "-c", exists=True, dir_okay=False),
    output_dir: Path = typer.Option(..., "--output-dir", "-o", help="Directory for the PNGs."),
    provider: str = typer.Option("mock", "--provider", "-p", help="Weather provider name."),
    minutes: int = typer.Option(
        90, "--minutes", "-m", min=1, max=1440, help="How many minutes ahead to render."
    ),
    now: datetime | None = typer.Option(
        None,
        "--now",
        help="Timezone-aware ISO 8601 start time (default: current time).",
        formats=["%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z"],
    ),
) -> None:
    """Render one frame per minute ahead of time, for hosting without a live server.

    Fetches the weather once, then writes OUTPUT_DIR/<orientation>/<minute>.png for each
    of the next MINUTES minutes in both orientations, where <minute> is the Unix time in
    minutes (seconds // 60), so a client finds the frame with ``$(( $(date +%s) / 60 ))``
    whatever its time zone. Also writes OUTPUT_DIR/<orientation>.png for the current
    minute. The clock is drawn without its "as of" caption: it shows the minute the frame
    is meant for.
    """
    settings = load_settings(config)
    start = (now or datetime.now(tz=timezone.utc)).replace(second=0, microsecond=0)
    if start.tzinfo is None:
        raise typer.BadParameter("--now needs a time zone offset")
    source = MockProvider(now=now) if provider == MockProvider.name else get_provider(provider)
    weather = source.fetch(settings.location, settings.units)
    orientations: tuple[Orientation, ...] = ("landscape", "portrait")
    for orientation in orientations:
        display = settings.display.model_copy(
            update={"orientation": orientation, "clock_caption": False}
        )
        frame_settings = settings.model_copy(update={"display": display})
        folder = output_dir / orientation
        folder.mkdir(parents=True, exist_ok=True)
        for offset in range(minutes):
            moment = start + timedelta(minutes=offset)
            image = render_dashboard(weather, frame_settings, now=moment)
            image.save(folder / f"{int(moment.timestamp()) // 60}.png", format="PNG")
            if offset == 0:
                image.save(output_dir / f"{orientation}.png", format="PNG")
    typer.echo(
        f"Rendered {minutes} minutes x {len(orientations)} orientations from "
        f"{weather.source!r} data, starting {start:%Y-%m-%d %H:%M %Z} -> {output_dir}"
    )


@app.command()
def serve(
    config: Path = typer.Option(
        DEFAULT_CONFIG,
        "--config",
        "-c",
        exists=True,
        dir_okay=False,
        envvar="PAPERWHITE_CONFIG",
        help="Configuration file (default: config.yaml in the working directory).",
    ),
    provider: str = typer.Option(
        "mock", "--provider", "-p", help="Weather provider name.", envvar="PAPERWHITE_PROVIDER"
    ),
    host: str = typer.Option(
        DEFAULT_HOST, "--host", help="Interface to listen on.", envvar="PAPERWHITE_HOST"
    ),
    port: int = typer.Option(
        DEFAULT_PORT, "--port", help="TCP port to listen on.", envvar="PAPERWHITE_PORT"
    ),
    state_dir: Path | None = typer.Option(
        None,
        "--state-dir",
        file_okay=False,
        envvar="PAPERWHITE_STATE_DIR",
        help="Directory that keeps the skin chosen at runtime across restarts "
        "(default: none, the choice is forgotten on restart).",
    ),
) -> None:
    """Fetch weather on a schedule and serve dashboard frames over HTTP on the LAN.

    Every option can also come from the environment (``PAPERWHITE_CONFIG``,
    ``PAPERWHITE_PROVIDER``, ``PAPERWHITE_HOST``, ``PAPERWHITE_PORT``,
    ``PAPERWHITE_STATE_DIR``), which is how the systemd unit configures it.
    """
    settings = load_settings(config)
    serve_forever(settings, get_provider(provider), host=host, port=port, state_dir=state_dir)


@app.command()
def skins() -> None:
    """List available skins."""
    for name in available_skins():
        typer.echo(name)


@app.command()
def providers() -> None:
    """List available weather providers."""
    for name in available_providers():
        typer.echo(name)


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(f"paperwhite-weather {__version__}")


if __name__ == "__main__":  # pragma: no cover
    app()
