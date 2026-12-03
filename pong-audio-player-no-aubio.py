"""
    # PONG PLAYER EXAMPLE

    HOW TO CONNECT TO HOST AS PLAYER 1
    > python pong-audio-player-no-aubio.py p1 --host_ip HOST_IP --host_port 5005 --player_ip YOUR_IP --player_port 5007

    HOW TO CONNECT TO HOST AS PLAYER 2
    > python pong-audio-player-no-aubio.py p2 --host_ip HOST_IP --host_port 5006 --player_ip YOUR_IP --player_port 5008

    about IP and ports: 127.0.0.1 means your own computer, change it to play across computer under the same network. port numbers are picked to avoid conflits.

    DEBUGGING:

    Type "setgame 1" at the prompt to start, or hum between LOW_HUM and
    HIGH_HUM, release it, and say "start" after the listening beep.

"""
import pyaudio
import argparse
import time

from pythonosc import osc_server
from pythonosc import dispatcher
from pythonosc import udp_client
from collections import deque
from pathlib import Path
from queue import Empty, Queue

import threading
# speech recognition (default using google, requiring internet, and is very slow; hint: either do not use speech or switch to a local and faster recognizer, such as sphinx)
import speech_recognition as sr
import wave
import numpy as np

mode = ''
debug = False
quit = False

host_ip = "127.0.0.1"
host_port_1 = 5005 # you are player 1 if you talk to this port
host_port_2 = 5006
player_1_ip = "127.0.0.1"
player_2_ip = "127.0.0.1"
player_1_port = 5007
player_2_port = 5008

player_ip = "127.0.0.1"
player_port = 0
host_port = 0

if __name__ == '__main__' :

    parser = argparse.ArgumentParser(description='Program description')
    parser.add_argument('mode', choices=('p1', 'p2'), help='player to control')
    parser.add_argument('--host_ip', type=str, required=False)
    parser.add_argument('--host_port', type=int, required=False)
    parser.add_argument('--player_ip', type=str, required=False)
    parser.add_argument('--player_port', type=int, required=False)
    parser.add_argument('--debug', action='store_true', help='show debug info')
    args = parser.parse_args()
    print("> run as " + args.mode)
    mode = args.mode
    if (args.host_ip):
        host_ip = args.host_ip
    if (args.host_port):
        host_port = args.host_port
    if (args.player_ip):
        player_ip = args.player_ip
    if (args.player_port):
        player_port = args.player_port
    if (args.debug):
        debug = True

# GAME INFO

# functions receiving messages from host

sample_rate = 44100
PLAYER_NUMBER = 1 if mode == 'p1' else 2
state_lock = threading.Lock()
game_state = {
    "playing": False,
    "level": None,
    "ball_position": None,
    "paddle_position": None,
    "big_paddle_active": False,
    "powerup": 0,
    "scores": (0, 0)
}

announcements = Queue()
score_announcements = deque()
game_paused = threading.Event()
sound_effects = deque(maxlen=8)

def on_receive_game(address, *args):
    with state_lock:
        game_state["playing"] = bool(args[0])
        if game_state["playing"]:
            game_paused.clear()
        else:
            game_state["ball_position"] = None
            game_paused.set()
    print("> game state: " + str(args[0]))
    # 0: menu, 1: game starts

def on_receive_ball(address, *args):
    with state_lock:
        if game_state["playing"]:
            game_state["ball_position"] = (args[0], args[1])

def on_receive_paddle(address, *args):
    with state_lock:
        game_state["paddle_position"] = (args[0], args[1])

def on_receive_hitpaddle(address, *args):
    sound_effects.append("paddle")
    print("> ball hit at paddle " + str(args[0]) )

def on_receive_ballout(address, *args):
    print("> ball went out on left/right side: " + str(args[0]) )

def on_receive_ballbounce(address, *args):
    sound_effects.append("wall")
    print("> ball bounced on up/down side: " + str(args[0]) )

def on_receive_scores(address, *args):
    scores = (args[0], args[1])
    with state_lock:
        if scores != game_state["scores"]:
            game_state["scores"] = scores
            score_announcements.append(scores)
    print("> scores now: " + str(args[0]) + " vs. " + str(args[1]))

def on_receive_level(address, *args):
    level = args[0]
    if level in (1, 2, 3):
        with state_lock:
            game_state["level"] = level
        announcements.put(f"level_{level}")
    print("> level now: " + str(args[0]))

def on_receive_powerup(address, *args):
    print("> powerup now: " + str(args[0]))
    cur = args[0]
    with state_lock:
        if game_state["powerup"] == cur:
            return
        game_state["powerup"] = cur
        game_state["big_paddle_active"] = False

    if cur == PLAYER_NUMBER:
        announcements.put("frozen")
    elif cur == PLAYER_NUMBER + 2:
        announcements.put("big_ready")


def on_receive_p1_bigpaddle(address, *args):
    on_receive_bigpaddle(1)

def on_receive_p2_bigpaddle(address, *args):
    on_receive_bigpaddle(2)

def on_receive_bigpaddle(player):
    if player != PLAYER_NUMBER:
        announcements.put("opponent_big_active")
        return
    with state_lock:
        if game_state["big_paddle_active"]:
            return
        game_state["big_paddle_active"] = True
    announcements.put("big_active")

def on_receive_hi(address, *args):
    print("> opponent says hi!")


dispatcher_player = dispatcher.Dispatcher()
dispatcher_player.map("/hi", on_receive_hi)
dispatcher_player.map("/game", on_receive_game)
dispatcher_player.map("/ball", on_receive_ball)
dispatcher_player.map("/paddle", on_receive_paddle)
dispatcher_player.map("/ballout", on_receive_ballout)
dispatcher_player.map("/ballbounce", on_receive_ballbounce)
dispatcher_player.map("/hitpaddle", on_receive_hitpaddle)
dispatcher_player.map("/scores", on_receive_scores)
dispatcher_player.map("/level", on_receive_level)
dispatcher_player.map("/powerup", on_receive_powerup)
dispatcher_player.map("/p1bigpaddle", on_receive_p1_bigpaddle)
dispatcher_player.map("/p2bigpaddle", on_receive_p2_bigpaddle)
# -------------------------------------#

# CONTROL

LOW_HUM = 200
HIGH_HUM = 300
MIN_VOLUME = 0.01
PADDLE_SPEED = 300


# example 1: speech recognition functions using google api
# -------------------------------------#
MIC_BLOCK = 1024
PITCH_BLOCKS = 3
MIN_PITCH_HZ = 55
MAX_PITCH_HZ = 600
HUM_TO_ARM_SECONDS = 0.55

voice_jobs = Queue(maxsize=1)
voice_busy = threading.Event()
command_listening = threading.Event()
command_cue_requested = threading.Event()
command_cue_finished = threading.Event()

def run_voice_command(command):
    phrase = " ".join(command.lower().strip(" .!?").split())

    if phrase in ("play", "start", "resume"):
        client.send_message('/setgame', 1)
        return True
    if phrase in ("pause", "stop", "menu"):
        client.send_message('/setgame', 0)
        return True
    if phrase in ("say hello", "say hi"):
        client.send_message('/hi', 0)
        return True

    with state_lock:
        playing = game_state["playing"]
        level = game_state["level"]
        big_paddle_ready = (
            game_state["powerup"] == PLAYER_NUMBER + 2
            and not game_state["big_paddle_active"]
        )

    if phrase == "current level":
        if playing:
            return False
        announcements.put(f"level_{level}" if level is not None else "level_unknown")
        return True

    if phrase in ("easy", "hard", "insane"):
        if playing:
            client.send_message('/setgame', 0)
            if not game_paused.wait(timeout=1.0):
                print("> The host did not confirm the pause.")
                return False
        level_map = {"easy": 1, "hard": 2, "insane": 3}
        client.send_message('/setlevel', level_map[phrase])
        return True
    if phrase in ("big paddle", "use big paddle", "big", "big puddle") and playing and big_paddle_ready:
        client.send_message('/setbigpaddle', 0)
        return True

    return False

def announce_command_failure(timed_out=False):
    if not timed_out:
        announcements.put("command_error")
        return

    with state_lock:
        playing = game_state["playing"]
    announcements.put("command_hint_playing" if playing else "command_hint_menu")


def listen_to_speech():
    r = sr.Recognizer()
    r.operation_timeout = 2.5
    while not quit:
        try:
            frames, timed_out = voice_jobs.get(timeout=0.1)
        except Empty:
            continue
        try:
            pcm = (np.clip(frames, -1.0, 1.0) * 32767).astype("<i2")
            audio = sr.AudioData(pcm.tobytes(), sample_rate, 2)
            phrase = r.recognize_google(audio)
            print(f"> heard: {phrase}")
            if not quit and not run_voice_command(phrase):
                announce_command_failure(timed_out)
        except sr.UnknownValueError:
            announce_command_failure(timed_out)
        except (sr.RequestError, OSError) as error:
            print(f"> speech recognition failed: {error}")
            announcements.put("command_error")
        finally:
            voice_busy.clear()
# -------------------------------------#

def volume_from_sound(frame):
    """Estimate volume of a frame of audio by Returning the RMS amplitude of the audio buffer (called frame in the argument)."""
    return np.sqrt(np.mean(frame**2))

def estimate_pitch(frame, sample_rate):
    """Estimate the fundamental pitch from repeating patterns in the waveform."""
    max_lag = min(int(sample_rate / MIN_PITCH_HZ) + 2, len(frame) // 2)
    if max_lag < 3:
        return 0.0
    samples = frame.astype(np.float64)
    samples -= samples.mean()

    # A YIN-style difference between the signal and each delayed copy.
    lags = np.arange(max_lag + 1)
    fft_size = 1 << (2 * len(samples) - 1).bit_length()
    spectrum = np.fft.rfft(samples, n=fft_size)
    correlation = np.fft.irfft(abs(spectrum) ** 2, n=fft_size)[:max_lag + 1]
    energy = np.concatenate(([0.0], np.cumsum(samples ** 2)))
    window_energy = energy[len(samples) - lags] + energy[-1] - energy[lags]
    differences = np.maximum(window_energy - 2 * correlation, 0)

    cumulative = np.cumsum(differences[1:])
    scores = np.ones(len(lags))
    np.divide(
        differences[1:] * lags[1:], cumulative, out=scores[1:], where=cumulative > 0
    )
    minima = np.flatnonzero(
        (scores[1:-1] < scores[:-2]) & (scores[1:-1] <= scores[2:])
    ) + 1
    candidates = minima[scores[minima] < 0.18]
    if not candidates.size:
        return 0.0

    # Prefer the shortest convincing period, with room for a strong overtone.
    candidate_scores = scores[candidates]
    best_score = candidate_scores.min()
    lag = candidates[candidate_scores <= best_score + 0.015][0]
    first_lag = candidates[0]
    if lag != first_lag:
        # Check that a longer period has its own spectral peak. Two unrelated
        # tones (for example, the player's hum and the ball) can also repeat.
        magnitude = abs(np.fft.rfft(samples * np.hanning(len(samples)), n=fft_size))
        lower_bin = round(fft_size / lag)
        first_bin = round(fft_size / first_lag)
        lower_peak = magnitude[lower_bin - 1:lower_bin + 2].max()
        first_peak = magnitude[first_bin - 1:first_bin + 2].max()
        if lower_peak < 0.08 * first_peak:
            lag = first_lag

    left, middle, right = scores[lag - 1:lag + 2]
    curvature = left - 2 * middle + right
    offset = 0.5 * (left - right) / curvature if curvature > 0 else 0.0
    return sample_rate / (lag + offset)


# Microphone input
# -------------------------------------#
def read_microphone():
    data = stream.read(MIC_BLOCK, exception_on_overflow=False)
    return np.frombuffer(data, dtype=np.float32)

def record_voice_command():
    # Wait for the command hum to end before playing the listening cue.
    release_by = time.monotonic() + 2.0
    quiet_frames = 0
    while not quit and time.monotonic() < release_by:
        if volume_from_sound(read_microphone()) < MIN_VOLUME:
            quiet_frames += 1
            if quiet_frames == 4:
                break
        else:
            quiet_frames = 0
    else:
        return

    command_listening.set()
    try:
        command_cue_finished.clear()
        command_cue_requested.set()
        cue_deadline = time.monotonic() + 2.0
        while not quit and not command_cue_finished.is_set():
            read_microphone()
            if time.monotonic() >= cue_deadline:
                return

        if quit:
            return
        print("> listening for a command")
        record_by = time.monotonic() + 4.0
        last_voice_at = None
        frames = []
        timed_out = True

        while not quit and time.monotonic() < record_by:
            samples = read_microphone()
            frames.append(samples)
            now = time.monotonic()
            if volume_from_sound(samples) >= MIN_VOLUME:
                last_voice_at = now
            elif last_voice_at is not None and now - last_voice_at >= 0.7:
                timed_out = False
                break

        if quit:
            return
        if last_voice_at is None:
            announce_command_failure(timed_out=True)
        else:
            voice_busy.set()
            voice_jobs.put_nowait((np.concatenate(frames), timed_out))
    finally:
        command_cue_requested.clear()
        command_listening.clear()

def sense_microphone():
    pitch_blocks = deque(maxlen=PITCH_BLOCKS)
    pitches = deque(maxlen=3)
    target_y = None
    neutral_since = None
    last_frame = time.monotonic()
    next_send = 0.0
    next_debug = 0.0

    while not quit:
        samples = read_microphone()
        volume = volume_from_sound(samples)
        pitch = 0.0
        if volume >= MIN_VOLUME:
            pitch_blocks.append(samples)
            if len(pitch_blocks) == pitch_blocks.maxlen:
                pitch = estimate_pitch(np.concatenate(pitch_blocks), sample_rate)
        else:
            pitch_blocks.clear()

        if MIN_PITCH_HZ <= pitch <= MAX_PITCH_HZ:
            pitches.append(pitch)
        else:
            pitches.clear()

        now = time.monotonic()
        elapsed = min(now - last_frame, 0.05)
        last_frame = now

        if debug and now >= next_debug:
            detected_pitch = f"{np.median(pitches):.0f} Hz" if pitches else "--"
            print(f"Pitch: {detected_pitch}  Volume: {volume:.3f}")
            next_debug = now + 0.25

        direction = 0
        command_pitch_held = False
        if len(pitches) == pitches.maxlen:
            smoothed = np.median(pitches)
            if LOW_HUM < smoothed < HIGH_HUM:
                command_pitch_held = True
            elif smoothed >= HIGH_HUM:
                direction = -1
            elif smoothed <= LOW_HUM:
                direction = 1

        # Check for commands before checking whether the paddle can move.
        if command_pitch_held and not voice_busy.is_set():
            if neutral_since is None:
                neutral_since = now
            elif now - neutral_since >= HUM_TO_ARM_SECONDS:
                record_voice_command()
                pitch_blocks.clear()
                pitches.clear()
                neutral_since = None
                target_y = None
                last_frame = time.monotonic()
                continue
        else:
            neutral_since = None

        with state_lock:
            paddles = game_state["paddle_position"]
            can_move = (
                game_state["playing"] and game_state["powerup"] != PLAYER_NUMBER
            )

        if not can_move or paddles is None:
            target_y = None
            continue

        paddle_y = paddles[PLAYER_NUMBER - 1]
        if direction == 0:
            target_y = paddle_y
            continue

        if target_y is None:
            target_y = paddle_y
        target_y = min(450, max(1, target_y + direction * PADDLE_SPEED * elapsed))
        command_y = round(target_y)

        if now >= next_send and command_y != paddle_y:
            client.send_message("/setpaddle", command_y)
            next_send = now + 0.04
# -------------------------------------#


# AUDIO OUTPUT

BALL_HUM_BOTTOM_HZ = 100
BALL_HUM_TOP_HZ = 400
BALL_HUM_VOLUME = 0.06


def row_for(y):
    y = min(450, max(0, y))
    return min(20, 1 + int(y * 20 / 450))


def pan_gains(x):
    angle = np.clip(x / 800, 0, 1) * np.pi / 2
    return np.array([np.cos(angle), np.sin(angle)], dtype=np.float32)


def make_tone(frequency, duration, volume):
    times = np.arange(int(duration * sample_rate)) / sample_rate
    tone = np.sin(2 * np.pi * frequency * times) * np.hanning(len(times))
    return (volume * tone).astype(np.float32)


def load_clip(path):
    with wave.open(str(path), "rb") as clip:
        audio_format = (clip.getnchannels(), clip.getsampwidth(), clip.getframerate())
        if audio_format != (1, 2, sample_rate):
            raise ValueError(f"{path.name} must be mono 16-bit PCM at {sample_rate} Hz")
        pcm = clip.readframes(clip.getnframes())
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768


def load_game_audio():
    folder = Path(__file__).resolve().parent
    voices = folder / "voice_clips"
    names = [
        f"{voice}_{number:02d}"
        for voice in ("paddle", "ball")
        for number in range(1, 21)
    ]
    names.extend([
        "frozen", "big_ready", "big_active", "score_intro", "score_zero", "score_to",
        "level_1", "level_2", "level_3", "level_unknown",
        "command_hint_playing", "command_hint_menu",
    ])
    clips = {name: load_clip(voices / f"{name}.wav") for name in names}

    clips["opponent_big_active"] = clips["big_active"]
    clips["command_error"] = make_tone(370, 0.16, 0.25)

    effects = folder / "sounds_ping_pong_8bit"
    clips["wall"] = load_clip(effects / "ping_pong_8bit_beeep.wav")
    clips["paddle"] = load_clip(effects / "ping_pong_8bit_plop.wav")
    clips["score"] = load_clip(effects / "ping_pong_8bit_peeeeeep.wav")
    return clips


def make_score_announcement(scores, clips):
    parts = [0.4 * clips["score"], clips["score_intro"]]
    for index, score in enumerate(scores):
        if index:
            parts.append(clips["score_to"])
        # Scores above twenty use the same voice, one digit at a time.
        numbers = (score,) if score <= 20 else map(int, str(score))
        for number in numbers:
            name = f"ball_{number:02d}" if number else "score_zero"
            parts.append(clips[name])
    return np.concatenate(parts)


def audio_worker(output, clips):
    block_size = 512
    radians_per_hz = 2 * np.pi / sample_rate
    pitch_ratio = BALL_HUM_TOP_HZ / BALL_HUM_BOTTOM_HZ
    ramp = np.linspace(0, 1, block_size, dtype=np.float32)
    silent = np.zeros(2, dtype=np.float32)
    hum_phase = 0.0
    hum_hz = BALL_HUM_BOTTOM_HZ
    hum_gains = silent
    command_cue = make_tone(1050, 0.085, 0.4)
    centered = np.ones(2, dtype=np.float32)
    opponent_pan = pan_gains(800 if PLAYER_NUMBER == 1 else 0)

    speech = np.zeros(0, dtype=np.float32)
    effect = np.zeros(0, dtype=np.float32)
    cue = np.zeros(0, dtype=np.float32)
    speech_pan = centered
    last_paddle_word = None

    while not quit:
        listening = command_listening.is_set()
        with state_lock:
            playing = game_state["playing"]
            ball = game_state["ball_position"]
            paddles = game_state["paddle_position"]

        if not playing:
            last_paddle_word = None
        target_hum_hz = hum_hz
        target_hum_gains = silent
        if playing and ball is not None:
            ball_x, ball_y = ball
            height = 1 - np.clip(ball_y / 450, 0, 1)
            target_hum_hz = BALL_HUM_BOTTOM_HZ * pitch_ratio ** height
            target_hum_gains = BALL_HUM_VOLUME * pan_gains(ball_x)
            if debug and not hum_gains.any():
                print(f"> ball tone started at {target_hum_hz:.0f} Hz (gain {BALL_HUM_VOLUME:g})")

        if listening or not playing:
            effect = effect[:0]
            sound_effects.clear()
        elif effect.size == 0 and sound_effects:
            effect = clips[sound_effects.popleft()]

        if command_cue_requested.is_set():
            command_cue_requested.clear()
            cue = command_cue

        if speech.size == 0:
            speech_pan = centered
            if score_announcements:
                speech = make_score_announcement(score_announcements.popleft(), clips)
            elif not listening:
                try:
                    announcement = announcements.get_nowait()
                except Empty:
                    announcement = None

                if announcement is not None:
                    speech = clips[announcement]
                    if announcement == "opponent_big_active":
                        speech_pan = opponent_pan
                elif playing and paddles is not None:
                    # Read the latest row at playback time so a moving paddle is still heard.
                    paddle_row = row_for(paddles[PLAYER_NUMBER - 1])
                    if paddle_row != last_paddle_word:
                        speech = clips[f"paddle_{paddle_row:02d}"]
                        last_paddle_word = paddle_row

        # Smooth pitch and pan changes without restarting the tone.
        frequencies = np.full(block_size, target_hum_hz, dtype=np.float32)
        frequencies = hum_hz + ramp * (target_hum_hz - hum_hz)
        phase_steps = radians_per_hz * frequencies
        phase_offsets = np.cumsum(phase_steps, dtype=np.float64) - phase_steps
        hum = np.sin(hum_phase + phase_offsets).astype(np.float32)
        gains = hum_gains + ramp[:, None] * (target_hum_gains - hum_gains)
        block = hum[:, None] * gains
        hum_phase = (hum_phase + phase_offsets[-1] + phase_steps[-1]) % (2 * np.pi)
        hum_hz = target_hum_hz
        hum_gains = target_hum_gains
        speech_chunk = speech[:block_size]
        effect_chunk = effect[:block_size]
        cue_chunk = cue[:block_size]
        block[:len(speech_chunk)] += 0.6 * speech_chunk[:, None] * speech_pan
        block[:len(effect_chunk)] += 0.25 * effect_chunk[:, None]
        block[:len(cue_chunk)] += 0.6 * cue_chunk[:, None]
        speech = speech[block_size:]
        effect = effect[block_size:]
        cue = cue[block_size:]

        output.write(block.tobytes())
        if cue_chunk.size and cue.size == 0:
            command_cue_finished.set()


def main():
    global client, stream, quit

    send_port = host_port or (host_port_1 if PLAYER_NUMBER == 1 else host_port_2)
    receive_port = player_port or (player_1_port if PLAYER_NUMBER == 1 else player_2_port)
    clips = load_game_audio()
    client = udp_client.SimpleUDPClient(host_ip, send_port)
    audio = pyaudio.PyAudio()

    try:
        stream = audio.open(
            format=pyaudio.paFloat32,
            channels=1,
            rate=sample_rate,
            input=True,
            frames_per_buffer=MIC_BLOCK,
        )
        output = audio.open(
            format=pyaudio.paFloat32,
            channels=2,
            rate=sample_rate,
            output=True,
            frames_per_buffer=512,
        )
        with osc_server.ThreadingOSCUDPServer(
            (player_ip, receive_port), dispatcher_player
        ) as player_server:
            threading.Thread(target=player_server.serve_forever, daemon=True).start()
            audio_thread = threading.Thread(target=audio_worker, args=(output, clips), daemon=True)
            microphone_thread = threading.Thread(target=sense_microphone, daemon=True)
            try:
                client.send_message("/connect", player_ip)
                print(f"> connected to server at {host_ip}:{send_port}")
                audio_thread.start()
                threading.Thread(target=listen_to_speech, daemon=True).start()
                microphone_thread.start()

                while True:
                    cmd = input("> send: ").split()
                    if len(cmd) == 1:
                        client.send_message("/" + cmd[0], 0)
                    elif len(cmd) == 2:
                        try:
                            value = int(cmd[1])
                        except ValueError:
                            print("> Enter a command followed by an integer.")
                            continue
                        client.send_message("/" + cmd[0], value)
            except (EOFError, KeyboardInterrupt):
                pass
            finally:
                quit = True
                player_server.shutdown()
                for worker in (audio_thread, microphone_thread):
                    if worker.ident is not None:
                        worker.join()
    finally:
        audio.terminate()


if __name__ == '__main__':
    main()
