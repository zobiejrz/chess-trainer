import hashlib
import importlib.util
import logging
import re
import threading
import time
from array import array
from importlib import resources
from pathlib import Path

import miniaudio
import pytest

from chess_trainer.audio import (
    BUNDLED_SOUNDS,
    AudioPlayer,
    AudioUnavailableError,
    BackgroundPlayer,
    Device,
    Mixer,
    Sound,
    Stream,
    bundled_samples,
    bundled_sound_data,
    decode,
    volume_gain,
)
from chess_trainer.audio.player import CHANNELS, SAMPLE_RATE


class FakeDevice:
    """Pulls samples like the audio thread would, when asked to."""

    def __init__(self) -> None:
        self.stream: Stream | None = None
        self.starts = 0
        self.stops = 0
        self.closed = False

    def start(self, stream: Stream) -> None:
        self.stream = stream
        self.starts += 1

    def stop(self) -> None:
        self.stream = None
        self.stops += 1

    def close(self) -> None:
        self.closed = True

    def pull(self, frames: int) -> array[int]:
        assert self.stream is not None
        return self.stream.send(frames)


class Factory:
    def __init__(self) -> None:
        self.devices: list[FakeDevice] = []

    def __call__(self, channels: int, sample_rate: int, buffer_ms: int) -> Device:
        assert (channels, sample_rate) == (CHANNELS, SAMPLE_RATE) and buffer_ms > 0
        self.devices.append(FakeDevice())
        return self.devices[-1]


SAMPLES = {Sound.MOVE: array("h", [1000] * 8), Sound.SOLVED: array("h", [30000] * 4)}


@pytest.fixture
def factory() -> Factory:
    return Factory()


@pytest.fixture
def player(factory: Factory) -> AudioPlayer:
    return AudioPlayer(SAMPLES, device_factory=factory, idle_seconds=None)


# --- bundled files ------------------------------------------------------------------------


def test_every_sound_has_a_bundled_file() -> None:
    assert set(BUNDLED_SOUNDS) == set(Sound)
    for bundled in BUNDLED_SOUNDS.values():
        assert 0 < bundled.gain <= 1


def test_bundled_files_match_their_licence_record() -> None:
    folder = resources.files("chess_trainer.resources").joinpath("sounds")
    record = folder.joinpath("LICENSE.md").read_text(encoding="utf-8")
    assert "CC0-1.0" in record
    for sound, bundled in BUNDLED_SOUNDS.items():
        digest = hashlib.sha256(bundled_sound_data(sound)).hexdigest()
        assert re.search(rf"`{re.escape(bundled.file_name)}`.*`{digest}`", record), sound


def test_bundled_sounds_decode_to_short_clips() -> None:
    samples = bundled_samples()
    assert set(samples) == set(Sound)
    for sound, clip in samples.items():
        seconds = len(clip) / CHANNELS / SAMPLE_RATE
        assert 0.05 < seconds < 1.0, sound
        assert max(abs(s) for s in clip) > 3000, sound  # audible


def test_decode_applies_gain() -> None:
    data = bundled_sound_data(Sound.MOVE)
    full, half = decode(data), decode(data, 0.5)
    assert len(full) == len(half)
    peak = max(range(len(full)), key=lambda i: abs(full[i]))
    assert abs(half[peak] - full[peak] / 2) <= 1


def test_decode_rejects_garbage() -> None:
    with pytest.raises(miniaudio.DecodeError):
        decode(b"not audio")


# --- mixer --------------------------------------------------------------------------------


def test_mixer_passes_a_single_sound_through_in_chunks() -> None:
    mixer = Mixer(2)
    mixer.add(array("h", range(10)))
    assert list(mixer.mix(2)) == [0, 1, 2, 3]
    assert list(mixer.mix(2)) == [4, 5, 6, 7]
    assert mixer.active
    assert list(mixer.mix(2)) == [8, 9]  # shorter: the device pads with silence
    assert not mixer.active
    assert list(mixer.mix(2)) == []


def test_mixer_sums_overlapping_sounds_and_clips() -> None:
    mixer = Mixer(1)
    mixer.add(array("h", [100, 200, 30000]))
    mixer.add(array("h", [1, 2, 30000, 4]))
    assert list(mixer.mix(4)) == [101, 202, 32767, 4]
    mixer.add(array("h", [-30000]))
    mixer.add(array("h", [-30000]))
    assert list(mixer.mix(1)) == [-32768]


def test_mixer_scales_by_gain() -> None:
    mixer = Mixer(1)
    mixer.add(array("h", [1000, -1000, 3]), 0.5)
    assert list(mixer.mix(3)) == [500, -500, 2]
    mixer.add(array("h", [1000, 1000]), 0.25)
    mixer.add(array("h", [30000, 30000]))
    assert list(mixer.mix(2)) == [30250, 30250]
    mixer.add(array("h", [1000]), 0.0)  # silent: not even a voice
    assert not mixer.active
    with pytest.raises(ValueError):
        mixer.add(array("h", [1]), 1.5)


def test_volume_gain_is_squared_and_clamped() -> None:
    assert volume_gain(100) == 1.0
    assert volume_gain(50) == 0.25
    assert volume_gain(0) == 0.0
    assert volume_gain(-5) == 0.0 and volume_gain(150) == 1.0


def test_mixer_limits_voices_and_validates_frames() -> None:
    mixer = Mixer(1)
    for value in range(20):
        mixer.add(array("h", [value]))
    assert list(mixer.mix(1)) == [sum(range(12, 20))]  # the 8 newest
    with pytest.raises(ValueError, match="whole frames"):
        Mixer(2).add(array("h", [1, 2, 3]))
    mixer.add(array("h"))
    assert not mixer.active


def test_mixer_is_thread_safe() -> None:
    mixer = Mixer(1)
    done = threading.Event()

    def pull() -> None:
        while not done.is_set():
            mixer.mix(64)

    reader = threading.Thread(target=pull)
    reader.start()
    for _ in range(2000):
        mixer.add(array("h", [1] * 50))
    done.set()
    reader.join()


# --- player -------------------------------------------------------------------------------


def test_plays_through_one_lazily_opened_device(player: AudioPlayer, factory: Factory) -> None:
    assert factory.devices == [] and not player.running
    player.play(Sound.MOVE)
    [device] = factory.devices
    assert player.running and device.starts == 1
    player.play(Sound.SOLVED)  # overlaps the move
    assert device.starts == 1
    assert list(device.pull(2)) == [31000] * 4
    assert list(device.pull(4)) == [1000] * 4
    player.play(Sound.CAPTURE)  # no samples for it: nothing happens
    assert list(device.pull(4)) == []


def test_plays_at_a_gain(player: AudioPlayer, factory: Factory) -> None:
    player.play(Sound.MOVE, 0.5)
    [device] = factory.devices
    assert list(device.pull(2)) == [500] * 4
    player.play(Sound.SOLVED, 0.0)  # silent: nothing is added
    assert list(device.pull(2)) == [500] * 4


def test_effect_gain_and_volume_scale_once(factory: Factory) -> None:
    """An effect's balancing gain and the volume are applied together, once per volume."""
    player = AudioPlayer(
        SAMPLES, gains={Sound.MOVE: 0.5}, device_factory=factory, idle_seconds=None
    )
    player.play(Sound.MOVE, 0.5)
    [device] = factory.devices
    assert list(device.pull(2)) == [250] * 4
    scaled = player._scaled[(Sound.MOVE, 0.25)]
    player.play(Sound.MOVE, 0.5)
    assert player._scaled[(Sound.MOVE, 0.25)] is scaled  # not scaled again
    player.play(Sound.SOLVED)  # no gain recorded: as decoded
    assert list(device.pull(2)) == [250 + 250 + 30000] * 4  # the second move still plays


def test_one_idle_timer_for_many_sounds(factory: Factory) -> None:
    player = AudioPlayer(SAMPLES, device_factory=factory, idle_seconds=0.2)
    player.play(Sound.MOVE)
    timer = player._idle_timer
    for _ in range(20):
        player.play(Sound.MOVE)
    assert player._idle_timer is timer  # no thread per sound
    factory.devices[0].pull(1000)
    deadline = time.monotonic() + 3
    while player.running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not player.running  # stopped after another quiet period
    player.close()


def test_background_player_forwards_once_loaded(factory: Factory) -> None:
    release = threading.Event()
    loaded = AudioPlayer(SAMPLES, device_factory=factory, idle_seconds=None)

    def load() -> AudioPlayer:
        release.wait(5)
        return loaded

    background = BackgroundPlayer(load)
    background.play(Sound.MOVE)  # still loading: skipped
    assert background.player is None and factory.devices == []
    release.set()
    assert background.wait(5) and background.player is loaded
    background.play(Sound.MOVE, 0.5)
    assert list(factory.devices[0].pull(2)) == [500] * 4
    background.close()
    assert factory.devices[0].closed

    silent = BackgroundPlayer(lambda: None)
    assert silent.wait(5)
    silent.play(Sound.MOVE)
    silent.close()


def test_stops_when_idle_and_restarts(player: AudioPlayer, factory: Factory) -> None:
    player.play(Sound.MOVE)
    [device] = factory.devices
    player.stop_if_idle()  # still playing
    assert player.running and device.stops == 0
    device.pull(100)
    player.stop_if_idle()
    assert not player.running and device.stops == 1
    player.play(Sound.MOVE)
    assert player.running and device.starts == 2 and len(factory.devices) == 1
    player.close()
    assert device.closed and not player.running
    player.play(Sound.MOVE)  # reopens
    assert len(factory.devices) == 2


def test_idle_timer_stops_the_device(factory: Factory) -> None:
    player = AudioPlayer(SAMPLES, device_factory=factory, idle_seconds=0.01)
    player.play(Sound.MOVE)
    factory.devices[0].pull(100)
    deadline = time.monotonic() + 2
    while player.running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not player.running
    player.close()


def test_without_a_device_it_is_silent(caplog: pytest.LogCaptureFixture) -> None:
    calls = 0

    def no_device(channels: int, sample_rate: int, buffer_ms: int) -> Device:
        nonlocal calls
        calls += 1
        raise AudioUnavailableError("no output device")

    player = AudioPlayer(SAMPLES, device_factory=no_device, idle_seconds=None)
    with caplog.at_level(logging.WARNING):
        player.play(Sound.MOVE)
        player.play(Sound.SOLVED)
    assert not player.available and not player.running
    assert calls == 1
    assert caplog.text.count("no audio output") == 1


def test_real_device_with_the_null_backend() -> None:
    """The miniaudio path end to end, without sound hardware."""

    def null_device(channels: int, sample_rate: int, buffer_ms: int) -> Device:
        device: Device = miniaudio.PlaybackDevice(
            nchannels=channels,
            sample_rate=sample_rate,
            buffersize_msec=buffer_ms,
            backends=[miniaudio.Backend.NULL],
        )
        return device

    player = AudioPlayer(bundled_samples(), device_factory=null_device, idle_seconds=None)
    for sound in Sound:
        player.play(sound)
    assert player.running
    time.sleep(0.1)  # let the device thread pull a few periods
    player.close()
    assert not player.running


def test_goal_chime_is_reproduced_by_its_script() -> None:
    """The bundled chime is exactly what `scripts/build_goal_sound.py` writes (§9.3)."""
    script = Path(__file__).parent.parent.parent / "scripts" / "build_goal_sound.py"
    spec = importlib.util.spec_from_file_location("build_goal_sound", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.chime_wav() == bundled_sound_data(Sound.GOAL)
