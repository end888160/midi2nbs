#!/usr/bin/env python3
import os
import sys
import tempfile
from colorama import Fore, Style
import logging

logging.basicConfig(level=logging.DEBUG, format='[%(levelname)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S')

TEMP = tempfile.gettempdir()
def comma_separate(num): return f"{num:,}".replace(",", " ")

def sanitize_cp1252(text: str) -> str:
	"""Replace non-ASCII characters with U+XXXX escapes for NBS CP1252 compatibility."""
	sanitized = ""
	for char in text:
		if 32 <= ord(char) <= 126: sanitized += char  # Printable ASCII
		else:
			ucodelen = max(4, len(f"{ord(char):X}"))  # Ensure at least 4 hex digits for readability
			if ucodelen % 2 != 0: # Pad to even length for better readability (e.g. U+00E9 -> [00E9] instead of [E9])
				ucodelen += 1
			sanitized += f"[{ord(char):0{ucodelen}X}]"
	return sanitized


try:
	import unicodedata
	import re
	from pypinyin import lazy_pinyin
	from pypinyin import Style as PinyinStyle
	from unidecode import unidecode
	import pykakasi
	from hangul_romanize import Transliter

	_kakasi = pykakasi.kakasi()

	def _romanise_japanese(text: str) -> str:
		"""Convert Japanese kana/kanji to romaji using kakasi (pure Python)."""
		result = _kakasi.convert(text)
		return " ".join(item["hepburn"] for item in result)

	# CJK Unicode block ranges
	_CJK_RANGES = [
		(0x4E00,  0x9FFF),   # CJK Unified Ideographs (covers most Chinese & Japanese kanji)
		(0x3400,  0x4DBF),   # CJK Extension A
		(0x20000, 0x2A6DF),  # CJK Extension B
		(0xF900,  0xFAFF),   # CJK Compatibility Ideographs
	]
	_KANA_RANGE = (0x3000, 0x30FF)  # Hiragana + Katakana + CJK punctuation
 
	_HANGUL_RANGES = [
		(0xAC00, 0xD7AF),   # Hangul Syllables
		(0x1100, 0x11FF),   # Hangul Jamo
		(0x3130, 0x318F),   # Hangul Compatibility Jamo
	]

	def _is_cjk(char: str) -> bool:
		"""True if the character is a CJK ideograph (Chinese/Japanese/Korean)."""
		for lo, hi in _CJK_RANGES:
			if lo <= ord(char) <= hi:
				return True
		return False

	def _is_japanese(text: str) -> bool:
		"""True if the text contains kana (reliable Japanese marker)."""
		return any(_KANA_RANGE[0] <= ord(c) <= _KANA_RANGE[1] for c in text)

	def _romanise_chinese(text: str) -> str:
		"""Convert hanzi to space-separated pinyin (no tone marks)."""
		return " ".join(lazy_pinyin(text, style=PinyinStyle.NORMAL))

	def _is_hangul(char: str) -> bool:
		cp = ord(char)
		for lo, hi in _HANGUL_RANGES:
			if lo <= cp <= hi:
				return True
		return False

	def _romanise_korean(text: str) -> str:
		"""Convert Hangul to Revised Romanization."""
		return Transliter().translit(text)

	def sanitize_text(text: str) -> str:
		"""
		Convert a song name of arbitrary Unicode origin to a CP1252-safe ASCII string.
		"""
		try:
			# Normalize unicode (compose accents, etc.)
			text = unicodedata.normalize("NFC", text)

			# Transliterate CJK segments
			segments = []
			buf = []
			buf_lang = None  # None = undecided, 'jp' = Japanese, 'cn' = Chinese, 'kr' = Korean

			def flush_buf():
				if not buf:
					return
				chunk = "".join(buf)
				if   buf_lang == 'jp': segments.append(_romanise_japanese(chunk))
				elif buf_lang == 'kr': segments.append(_romanise_korean(chunk))
				else: segments.append(_romanise_chinese(chunk))
				buf.clear()

			for char in text:
				if _is_cjk(char) or (_KANA_RANGE[0] <= ord(char) <= _KANA_RANGE[1]) or _is_hangul(char):
					# Decide language of this CJK segment by kana/Hangul presence
					char_is_kana = _KANA_RANGE[0] <= ord(char) <= _KANA_RANGE[1]
					char_is_hangul = _is_hangul(char)
					if buf_lang is None:
						if char_is_hangul: buf_lang = 'kr'
						elif char_is_kana or _is_japanese(text): buf_lang = 'jp'
						else: buf_lang = 'cn'
					buf.append(char)
				else:
					flush_buf()
					buf_lang = None
					segments.append(char)

			flush_buf()
			text = "".join(segments)

			text = unidecode(text) # Transliterate remaining non-ASCII (accents, symbols, Cyrillic, etc.)
			text = sanitize_cp1252(text) # Escape any remaining non-CP1252 characters (should be rare after unidecode, unless it has symbols)
			text = re.sub(r"\s+", " ", text).strip()

			return text or "Untitled"
		except Exception as e:
			logging.warning(f"❌ Failed to sanitize song name: {e}")
			return sanitize_cp1252(text) or "Untitled"
except ImportError:
	logging.warning("CJK sanitization dependencies are not installed. Install the required packages to enable CJK sanitization: `pip install pypinyin pykakasi hangul-romanize`")
 
	def sanitize_text(text: str) -> str: return sanitize_cp1252(text)

except Exception as e:
	logging.warning(f"Warning: Failed to set up CJK sanitization, song names will be sanitized with a fallback method that may produce less readable results. Error details: {e}")

	def sanitize_text(text: str) -> str: return sanitize_cp1252(text)

def format_duration(seconds, ms:bool=True):
	""" Format a duration in seconds to a human-readable string. """
	days, remainder = divmod(seconds, 86400)  # 86400 seconds in a day
	hours, remainder = divmod(remainder, 3600)
	minutes, remainder = divmod(remainder, 60)
	seconds, milliseconds = divmod(remainder, 1)  # Get milliseconds
	milliseconds = int(milliseconds * 1000)  # Convert to ms

	if ms: time_str = f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}.{milliseconds:03}"
	else: time_str = f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}"

	if days > 0: return f"{int(days)}d {time_str}"
	return time_str


import mido
import pynbs
from tqdm import tqdm

MC_MIDI_KEY_MIN    = 54    # F#3
MC_MIDI_KEY_MAX    = 78    # F#5
INSTRUMENT         = 0     # Harp (grass block/air)
PERCUSSION_CHANNEL = 9     # General MIDI channel 10 (index 9), reserved for percussion
BASE_TPS           = 10.0  # Fixed NBS tempo: this never changes

INSTRUMENT_SUSTAIN = { # List of instruments that sustains e.g. reed, pipe, lead...
# Piano:
	1: False, # Acoustic Grand Piano
	2: False, # Bright Acoustic Piano
	3: False, # Electric Grand Piano
	4: False, # Honky-tonk Piano
	5: False, # Electric Piano 1
	6: False, # Electric Piano 2
	7: False, # Harpsichord
	8: False, # Clavinet

# Chromatic Percussion:
	9: False, # Celesta
	10: False, # Glockenspiel
	11: False, # Music Box
	12: False, # Vibraphone
	13: False, # Marimba
	14: False, # Xylophone
	15: False, # Tubular Bells
	16: False, # Dulcimer

# Organ:
	17: True, # Drawbar Organ
	18: True, # Percussive Organ
	19: True, # Rock Organ
	20: True, # Church Organ
	21: True, # Reed Organ
	22: True, # Accordion
	23: True, # Harmonica
	24: True, # Tango Accordion

# Guitar:
	25: False, # Acoustic Guitar (nylon)
	26: False, # Acoustic Guitar (steel)
	27: False, # Electric Guitar (jazz)
	28: False, # Electric Guitar (clean)
	29: False, # Electric Guitar (muted)
	30: True, # Overdriven Guitar
	31: True, # Distortion Guitar
	32: True, # Guitar harmonics

# Bass:
	33: False, # Acoustic Bass
	34: False, # Electric Bass (finger)
	35: False, # Electric Bass (pick)
	36: False, # Fretless Bass
	37: False, # Slap Bass 1
	38: False, # Slap Bass 2
	39: False, # Synth Bass 1
	40: False, # Synth Bass 2

# Strings:
	41: True, # Violin
	42: True, # Viola
	43: True, # Cello
	44: True, # Contrabass
	45: True, # Tremolo Strings
	46: False, # Pizzicato Strings
	47: False, # Orchestral Harp
	48: False, # Timpani

# Strings (continued):
	49: True, # String Ensemble 1
	50: True, # String Ensemble 2
	51: True, # Synth Strings 1
	52: True, # Synth Strings 2
	53: True, # Choir Aahs
	54: True, # Voice Oohs
	55: True, # Synth Voice
	56: False, # Orchestra Hit

# Brass:
	57: True, # Trumpet
	58: True, # Trombone
	59: True, # Tuba
	60: True, # Muted Trumpet
	61: True, # French Horn
	62: True, # Brass Section
	63: True, # Synth Brass 1
	64: True, # Synth Brass 2

# Reed:
	65: True, # Soprano Sax
	66: True, # Alto Sax
	67: True, # Tenor Sax
	68: True, # Baritone Sax
	69: True, # Oboe
	70: True, # English Horn
	71: True, # Bassoon
	72: True, # Clarinet

# Pipe:
	73: True, # Piccolo
	74: True, # Flute
	75: True, # Recorder
	76: True, # Pan Flute
	77: True, # Blown Bottle
	78: True, # Shakuhachi
	79: True, # Whistle
	80: True, # Ocarina

# Synth Lead:
	81: True, # Lead 1 (square)
	82: True, # Lead 2 (sawtooth)
	83: True, # Lead 3 (calliope)
	84: True, # Lead 4 (chiff)
	85: True, # Lead 5 (charang)
	86: True, # Lead 6 (voice)
	87: True, # Lead 7 (fifths)
	88: True, # Lead 8 (bass + lead)

# Synth Pad:
	89: True, # Pad 1 (new age)
	90: True, # Pad 2 (warm)
	91: True, # Pad 3 (polysynth)
	92: True, # Pad 4 (choir)
	93: True, # Pad 5 (bowed)
	94: True, # Pad 6 (metallic)
	95: True, # Pad 7 (halo)
	96: True, # Pad 8 (sweep)

# Synth Effects:
	97: False, # FX 1 (rain)
	98: True, # FX 2 (soundtrack)
	99: False, # FX 3 (crystal)
	100: False, # FX 4 (atmosphere)
	101: False, # FX 5 (brightness)
	102: False, # FX 6 (goblins)
	103: False, # FX 7 (echoes)
	104: False, # FX 8 (sci-fi)

# Ethnic:
	105: False, # Sitar
	106: False, # Banjo
	107: False, # Shamisen
	108: False, # Koto
	109: False, # Kalimba
	110: True, # Bag pipe
	111: True, # Fiddle
	112: True, # Shanai

# Percussive:
	113: True, # Tinkle Bell
	114: True, # Agogo
	115: True, # Steel Drums
	116: True, # Woodblock
	117: True, # Taiko Drum
	118: True, # Melodic Tom
	119: True, # Synth Drum

# Sound effects:
	120: False, # Reverse Cymbal
	121: False, # Guitar Fret Noise
	122: False, # Breath Noise
	123: True, # Seashore
	124: True, # Bird Tweet
	125: True, # Telephone Ring
	126: True, # Helicopter
	127: True, # Applause
	128: False, # Gunshot
}

def flatten_midi_tempo(
	mid: mido.MidiFile,
	tempo_map: list,
	target_bpm: float | None = None,
) -> mido.MidiFile:
	"""
	Resample all MIDI events from a variable-tempo file onto a constant-BPM grid,
	preserving absolute note timing in seconds.
	"""
	tpb = mid.ticks_per_beat

	if target_bpm is None: target_bpm = mido.tempo2bpm(tempo_map[0][1]) # Use the first explicit tempo, falling back to 120 BPM

	target_tempo_us = mido.bpm2tempo(target_bpm)  # microseconds per beat

	new_mid = mido.MidiFile(ticks_per_beat=tpb, type=mid.type)

	for i, track in tqdm(enumerate(mid.tracks), desc="Flattening MIDI", total=len(mid.tracks), delay=2):
		new_track = mido.MidiTrack()
		new_mid.tracks.append(new_track)

		# Inject a single tempo event at the start of track 0
		if i == 0:
			new_track.append(
				mido.MetaMessage("set_tempo", tempo=target_tempo_us, time=0)
			)

		# Collect (abs_seconds, msg) pairs for this track
		abs_tick = 0
		events: list[tuple[float, mido.Message]] = []
		for msg in track:
			abs_tick += msg.time
			abs_sec = ticks_to_seconds(abs_tick, tempo_map, tpb)
			events.append((abs_sec, msg))

		# Re-encode absolute seconds → ticks at constant target tempo
		prev_new_tick = 0
		for abs_sec, msg in events:
			if msg.type == "set_tempo":
				continue  # strip all original tempo changes
			new_abs_tick = round(
				mido.second2tick(abs_sec, tpb, target_tempo_us)
			)
			delta = new_abs_tick - prev_new_tick
			new_track.append(msg.copy(time=max(0, delta)))
			prev_new_tick = new_abs_tick

	return new_mid


def bpm_to_base_tps(bpm: float) -> float:
	""" Convert BPM to NBS BASE_TPS, rounding to the nearest 0.01. """
	return round(bpm / 12 * 100) / 100  # rounded to NBS 0.01 resolution

def build_tempo_map(mid: mido.MidiFile) -> list:
	"""
	Build a tempo map by scanning ALL tracks, then sorting by absolute tick.
	The MIDI spec recommends tempo events in track 0, but many DAWs don't follow this.
	"""
	events = []
	for track in tqdm(mid.tracks, desc="Scanning MIDI", total=len(mid.tracks), delay=2):
		abs_tick = 0
		for msg in track:
			abs_tick += msg.time
			if msg.type == "set_tempo":
				events.append((abs_tick, msg.tempo))

	# Sort and deduplicate: if two tracks both have a tempo event at the same tick,
	# keep only the last one (matches how most MIDI players resolve conflicts).
	events.sort(key=lambda x: x[0])
	seen_ticks = {}
	for tick, tempo in tqdm(events, desc="Scanning MIDI", total=len(events), delay=2):
		seen_ticks[tick] = tempo  # last write wins per tick

	tempo_map = [(0, 500_000)]  # MIDI default: 120 BPM (= 500,000 microseconds per beat)
	logging.debug(f"Tempo Map: Initial tempo map: {tempo_map[0][1] / 1000:.1f} ms/beat ({mido.tempo2bpm(tempo_map[0][1]):.2f} BPM)")
	for tick, tempo in tqdm(sorted(seen_ticks.items()), desc="Building Tempo Map", total=len(seen_ticks), delay=2):
		if tick == 0:
			tempo_map[0] = (0, tempo)  # override default if tick-0 event exists
		else:
			tempo_map.append((tick, tempo))
			logging.debug(f"Tempo Map: Tempo change at tick {tick}: {tempo / 1000:.1f} ms/beat ({mido.tempo2bpm(tempo):.2f} BPM)")

	return tempo_map


def ticks_to_seconds(abs_tick: int, tempo_map: list, tpb: int) -> float:
	""" Convert absolute ticks to seconds at constant tempo. """
	seconds = 0.0
	prev_tick, prev_tempo = tempo_map[0]
	for change_tick, new_tempo in tempo_map[1:]:
		if abs_tick <= change_tick:
			break
		seconds += mido.tick2second(change_tick - prev_tick, tpb, prev_tempo)
		prev_tick, prev_tempo = change_tick, new_tempo
	seconds += mido.tick2second(abs_tick - prev_tick, tpb, prev_tempo)
	return seconds

def extract_notes(
		mid: mido.MidiFile, 
		tempo_map: list, 
		ignore_channels: list=[], 
		ignore_instruments: list=[],
		sustain: bool=False,
		pitch_bend: bool=False,
		effective_tps: float=40.0
	) -> list:
	tpb = mid.ticks_per_beat
	notes = []
	channel_programs = {}
	
	# Track a history of pitch positions: channel_pitch_history[channel] = [(abs_tick, cents), ...]
	channel_pitch_history = {i: [(0, 0)] for i in range(16)}

	# Track active notes: (channel, note) -> (start_abs_tick, start_abs_sec)
	active_notes = {}

	# Pre-populate the global pitch change history timelines across all tracks
	for track in mid.tracks:
		abs_tick = 0
		for msg in track:
			abs_tick += msg.time
			if msg.is_meta or msg.type in ('sysex', 'quarter_frame', 'songpos', 'song_select', 'tune_request'):
				continue
			if msg.type == "pitchwheel":
				cents = round((msg.pitch / 8192) * 200)
				channel_pitch_history[msg.channel].append((abs_tick, cents))

	# Find the exact pitch offset at any arbitrary absolute tick
	def get_pitch_at_tick(channel: int, target_tick: int) -> int:
		if not pitch_bend:
			return 0
		history = channel_pitch_history[channel]
		# Find the latest pitch change that occurred on or before target_tick
		current_cents = 0
		for change_tick, cents in history:
			if change_tick > target_tick:
				break
			current_cents = cents
		return current_cents

	# Standard extraction processing
	all_msg_count = sum(len(track) for track in mid.tracks)
	with tqdm(total=all_msg_count, desc="Extracting notes", unit="msg") as pbar:
		for track in mid.tracks:
			abs_tick = 0
			for msg in track:
				abs_tick += msg.time
				pbar.update(1)

				if msg.is_meta or msg.type in ('sysex', 'quarter_frame', 'songpos', 'song_select', 'tune_request'):
					continue

				if msg.type == "program_change":
					channel_programs[msg.channel] = msg.program
					continue

				if msg.channel == PERCUSSION_CHANNEL or msg.channel in ignore_channels:
					continue
				
				current_prog = channel_programs.get(msg.channel, 0)
				if current_prog in ignore_instruments:
					continue

				# Handle Note On
				if msg.type == "note_on" and msg.velocity > 0:
					abs_sec = ticks_to_seconds(abs_tick, tempo_map, tpb)
					state_key = (msg.channel, msg.note)
					
					if state_key in active_notes:
						start_tick, start_sec = active_notes.pop(state_key)
						onset_pitch = get_pitch_at_tick(msg.channel, start_tick)
						notes.append((start_sec, msg.note, onset_pitch))
					
					# Track both tick positions and seconds
					active_notes[state_key] = (abs_tick, abs_sec)

				# Handle Note Off / Note On with 0 Velocity
				elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
					state_key = (msg.channel, msg.note)
					if state_key in active_notes:
						start_tick, start_sec = active_notes.pop(state_key)
						end_sec = ticks_to_seconds(abs_tick, tempo_map, tpb)
						
						does_sustain = INSTRUMENT_SUSTAIN.get(current_prog + 1, False)
						
						if sustain and does_sustain:
							start_grid_tick = round(start_sec * effective_tps)
							end_grid_tick = round(end_sec * effective_tps)
							
							# Distribute the note ticks along the NBS grid
							for t in range(start_grid_tick, end_grid_tick):
								simulated_sec = t / effective_tps
								
								# Map the current grid tick back into native MIDI ticks, then map that back into the NBS grid
								native_midi_tick = start_tick + round((t - start_grid_tick) * (tpb / (effective_tps / (mido.tempo2bpm(tempo_map[0][1]) / 60.0))))
								
								# Dynamically fetch the pitch wheel value at the native MIDI tick
								current_pitch = get_pitch_at_tick(msg.channel, native_midi_tick)
								notes.append((simulated_sec, msg.note, current_pitch))
						else:
							# Standard behavior: single instance with pitch evaluated at onset
							onset_pitch = get_pitch_at_tick(msg.channel, start_tick)
							notes.append((start_sec, msg.note, onset_pitch))

			# Clean up unclosed notes
			for state_key, (start_tick, start_sec) in active_notes.items():
				onset_pitch = get_pitch_at_tick(state_key[0], start_tick)
				notes.append((start_sec, state_key[1], onset_pitch))
			active_notes.clear()

	notes.sort(key=lambda x: x[0])
	return notes


def optimize_tps(notes: list, min_tps=5.0, max_tps=40.0, max_notes=-1, step_size=0.05) -> float:
	""" Finds the TPS that results in the least amount of rounding error. """
	best_tps = 10.0
	lowest_error = float('inf')
	
	# We only need a sample of notes to find the tempo (first 200 is plenty)
	if max_notes == -1: max_notes = len(notes) # Use all notes
	
	if max_notes > 0: sample_times = [n[0] for n in notes[:max_notes]]
	else:raise ValueError(
		f"Invalid value for max_notes: {max_notes}")
	
	# Test TPS values in small increments
	# 5.0 to 40.0 covers everything from slow redstone to high-precision Notebots
	tps_range = [x * step_size for x in range(int(min_tps*20), int(max_tps*20))]
	with tqdm(total=len(tps_range), desc="Optimizing TPS") as pbar:
		for tps in tps_range:
			total_error = 0
			for t in sample_times:
				ideal_tick = t * tps
				# Error is the distance to the nearest whole tick
				total_error += abs(ideal_tick - round(ideal_tick))
			
			if total_error < lowest_error:
				lowest_error = total_error
				best_tps = tps
			pbar.set_postfix({"TPS": best_tps, "Error": lowest_error})
			pbar.update(1)
				
	return best_tps

# Should hash the MIDI content instead:
import hashlib
def generate_midi_hash(mid, ignore_channels, ignore_instruments,
					   transpose=0, tempo_modifier=1.0, sustain=False, pitch_bend=False, override_tps=None, no_fit_range=False) -> str:
	""" Generates a hash of the MIDI file content. """
	h = hashlib.blake2b()
	for track in mid.tracks:
		for msg in track:
			h.update(str(msg).encode())
	for v in ignore_channels: h.update(str(v).encode())
	for v in ignore_instruments: h.update(str(v).encode())
	h.update(str(transpose).encode())
	h.update(str(tempo_modifier).encode())
	return h.hexdigest()[:16]

def transpose_to_mc_range(midi_key: int, octave_shift: int = 1) -> int:
	"""
	Fits note within MC range by octave shifting without changing pitch class (keeping harmony).
	If still out of range after all shifts, clamps to nearest edge.
	"""
	while midi_key < MC_MIDI_KEY_MIN: midi_key += 12 * octave_shift
	while midi_key > MC_MIDI_KEY_MAX: midi_key -= 12 * octave_shift
	return max(MC_MIDI_KEY_MIN, min(MC_MIDI_KEY_MAX, midi_key))

def build_nbs_notes(
	notes_raw: list, 
	effective_tps: float, 
	no_duplicate_notes: bool=False, 
	octave_shift: int=1,
	fit_range: bool=False
	) -> tuple[list, int]:
	"""
	Distribute notes across layers so no two notes share the same (tick, layer).
	If no_duplicate_notes, deduplicate same note at same tick, keeping lowest layer.
	Returns (list of pynbs.Note, number of layers used).
	"""
	tick_layers = {}  # tick -> next available layer index

	nbs_notes = []
	with tqdm(notes_raw, desc="Building NBS notes", delay=2) as pbar:
		for abs_sec, midi_key, pitch_cents in pbar:
			nbs_tick = round(abs_sec * effective_tps)
			# adjust midi key by pitch bend
			midi_key += round(pitch_cents / 100)
			if fit_range: 
				nbs_key = transpose_to_mc_range(midi_key, octave_shift=octave_shift) - 21  # MIDI A0=21 maps to NBS key 0
			else:
				nbs_key = midi_key - 21
				# `struct.error: 'B' format requires 0 <= number <= 255`
				# workaround: clamp to nearest edge
				nbs_key = max(0, min(255, nbs_key))

			if nbs_tick not in tick_layers:
				tick_layers[nbs_tick] = 0
			layer = tick_layers[nbs_tick]
			tick_layers[nbs_tick] += 1

			nbs_notes.append(pynbs.Note(
				tick=nbs_tick,
				layer=layer,
				instrument=INSTRUMENT,
				key=nbs_key,
				velocity=100,
				panning=0,
				# pitch=pitch_cents # In-game note block doesn't have pitch modulation
			))

	if no_duplicate_notes:
		dedup = {}
		for note in nbs_notes:
			key = (note.tick, note.key)
			if key not in dedup or note.layer < dedup[key].layer:
				dedup[key] = note
		nbs_notes = list(dedup.values())

	nbs_notes.sort(key=lambda n: (n.tick, n.layer))
	num_layers = max((n.layer for n in nbs_notes), default=0) + 1
	return nbs_notes, num_layers

def ansi_link(text: str, url: str) -> str:
	"""
	Wrap the given text in ANSI escape codes to create a clickable hyperlink in supported terminals.
	"""
	return f"\033]8;;{url}\033\\{text}\033]8;;\033\\"

def count_color_grad(count: int, grad: dict[int, tuple[int, int, int]]) -> str:
    """
    Apply a dynamic multi-stop gradient of colors to a numeric value.
    
    grad format:
    {
        1: (0, 255, 128),
        12: (240, 220, 0),
        40: (255, 90, 0),
        80: (255, 0, 50)
    }
    Any value greater than the highest key will use a special fallback or 
    stay pinned to the final color, depending on requirements.
    """
    if not grad: return str(count)
        
    # 1Sort the thresholds to guarantee color order
    thresholds = sorted(grad.keys())
    
    # Boundary check, If count is below or equal to the lowest point
    if count <= thresholds[0]:
        r, g, b = grad[thresholds[0]]
        return f"\033[38;2;{r};{g};{b}m{count}\033[0m"
        
    # Boundary check, If count exceeds the highest point defined in the dict
    if count > thresholds[-1]:
        if thresholds[-1] == 80: 
            r, g, b = (140, 0, 255) # Deep Violet chaos threshold
        else:
            r, g, b = grad[thresholds[-1]] # Default: Pin to max configured color
        return f"\033[38;2;{r};{g};{b}m{count}\033[0m"

    # Loop through to find which bracket 'count' resides in
    for i in range(len(thresholds) - 1):
        lower = thresholds[i]
        upper = thresholds[i + 1]
        
        if lower < count <= upper:
            # Calculate interpolation factor t (0.0 to 1.0)
            t = (count - lower) / (upper - lower)
            
            rgb_lower = grad[lower]
            rgb_upper = grad[upper]
            
            # Linearly interpolate across each channel
            r = int(rgb_lower[0] + (rgb_upper[0] - rgb_lower[0]) * t)
            g = int(rgb_lower[1] + (rgb_upper[1] - rgb_lower[1]) * t)
            b = int(rgb_lower[2] + (rgb_upper[2] - rgb_lower[2]) * t)
            
            return f"\033[38;2;{r};{g};{b}m{count}\033[0m"

    return f"\033[0m{count}"


ANSI_ITALIC = "\033[3m"

def convert(input_path: str, 
			output_path: str, 
			precision: int=4, 
			transpose: int=0, 
			ignore_instruments: list=[], 
			ignore_channels: list=[], 
			no_duplicate_notes: bool=False, 
			octave_shift: int=1, 
			auto_tempo: bool=False,
			no_cache: bool=False,
			test: bool=False,
			polyphony: int=-1,
			tempo_modifier: float=1.0,
			sustain: bool=False,
			pitch_bend: bool=False,
			override_tps=None,
			no_fit_range: bool=False
   ):
	if polyphony < -1 or polyphony == 0:
		logging.error(f"Invalid polyphony value: {polyphony}. Must be -1 (no limit) or a positive integer.")
		sys.exit(1)

	if not os.path.exists(input_path):
		logging.error(f"Input file does not exist: {input_path}")
		sys.exit(1)

	mid = mido.MidiFile(input_path)

	midi_hash = generate_midi_hash(mid, ignore_channels, ignore_instruments, transpose, tempo_modifier, sustain, pitch_bend, override_tps, no_fit_range)
	logging.debug(f"Cache: Calculated MIDI hash: {midi_hash}")
 
	if not transpose == 0:
		logging.info(f"Transposing MIDI notes by {transpose} semitones")
		for track in mid.tracks:
			for msg in track:
				if msg.type == "note_on" or msg.type == "note_off":
					msg.note += transpose
	if not tempo_modifier == 1.0:
		logging.info(f"Modifying MIDI tempo by a factor of {tempo_modifier:.2f}")
		for track in tqdm(mid.tracks, desc="Modifying Tempo", total=len(mid.tracks), delay=2):
			for msg in track:
				if msg.type == "set_tempo":
					original_bpm = mido.tempo2bpm(msg.tempo)
					new_bpm = original_bpm * tempo_modifier
					msg.tempo = mido.bpm2tempo(new_bpm)
					logging.debug(f"Tempo change at tick {msg.time}: {original_bpm:.2f} BPM → {new_bpm:.2f} BPM")
	tempo_map = build_tempo_map(mid)

	opening_bpm = mido.tempo2bpm(tempo_map[0][1])
 
	flat_midi_cache_path = os.path.join(TEMP, f"flat-midi-cache-{midi_hash}.mid")
	if os.path.exists(flat_midi_cache_path) and not no_cache:
		mid_flat = mido.MidiFile(flat_midi_cache_path)
		logging.debug(f"Cache: Loaded flattened MIDI from cache: {flat_midi_cache_path}")
	else:
		mid_flat = flatten_midi_tempo(
	  		mid=mid, 
			tempo_map=tempo_map, 
		 	target_bpm=opening_bpm)
  
		if not no_cache:
			# Fix: Pass the path string directly, do not open() it manually.
			mid_flat.save(flat_midi_cache_path)
			logging.debug(f"Cache: Flattened MIDI cached to: {flat_midi_cache_path}")
	tempo_map_flat = build_tempo_map(mid_flat)

	note_cache_path = os.path.join(TEMP, f"note-cache-{midi_hash}.txt")
	if os.path.exists(note_cache_path) and not no_cache:
		cached_notes = []
		with open(note_cache_path, "r") as f:
			for line in f:
				abs_sec, midi_key, pitch_cents = line.strip().split("\t")
				cached_notes.append((float(abs_sec), int(midi_key), int(pitch_cents)))
		logging.debug(f"Cache: Loaded extracted notes from cache: {note_cache_path}")
		notes_raw = cached_notes
	else:
		notes_raw = extract_notes(
	  		mid=mid_flat, 
			tempo_map=tempo_map_flat, 
		 	ignore_channels=ignore_channels, 
		   	ignore_instruments=ignore_instruments,
		  	sustain=sustain, 
			pitch_bend=pitch_bend
		)
		# generate hash for caching
		
		if not no_cache:
			with open(note_cache_path, "w") as f:
				for abs_sec, midi_key, pitch_cents in notes_raw:
					f.write(f"{abs_sec:.6f}\t{midi_key}\t{pitch_cents}\n")
				logging.debug(f"Cache: Extracted notes cached to: {note_cache_path}")
	
	if not notes_raw:
		logging.error("No melodic notes found in MIDI.")
		sys.exit(1)
  
	if override_tps is not None:
		effective_tps = override_tps
	else:
		if auto_tempo:
			# Temporarily grab quick samples to calculate auto-tempo framework
			raw_ticks = []
			for track in tqdm(mid_flat.tracks, desc="Calculating raw ticks", unit="tracks", delay=2):
				t = 0
				for m in track:
					t += m.time
					if m.type == "note_on" and m.velocity > 0:
						raw_ticks.append(ticks_to_seconds(t, tempo_map_flat, mid_flat.ticks_per_beat))
			
			# Fake an optimization profile list to secure your baseline tps
			base_optimized_tps = optimize_tps([(sec, 0) for sec in raw_ticks])
			effective_tps = base_optimized_tps * precision
			logging.debug(f"Tempo Map: Base optimized tps: {base_optimized_tps}")
		else:
			effective_tps = BASE_TPS * precision

	# effective_tps = BASE_TPS * precision
	nbs_notes, num_layers = build_nbs_notes(
	 	notes_raw=notes_raw, 
		effective_tps=effective_tps, 
		no_duplicate_notes=no_duplicate_notes, 
  		octave_shift=octave_shift,
		fit_range=not no_fit_range
	)
	song_length = nbs_notes[-1].tick
 
	
	# if song_length > 65535 = error because NBS format uses unsigned short for tick values
	# `struct.error: 'H' format requires 0 <= number <= 65535``
	if song_length > 65535:
		if override_tps is None:
			logging.warning(f"Song length of {song_length} ticks exceeds NBS format limit of 65535. Attempting to reduce precision to fit within limits.")
			# TODO: try with lower precision, if still too long, prompt user to confirm saving a truncated file, part file or abort
			while song_length > 65535:
				if precision == 1:
					logging.error(f"Cannot reduce precision further to fit song length within NBS limits ({song_length} > 65535). Consider manually editing the MIDI to shorten it or try to force TPS with --tps.")
				precision //= 2
				if auto_tempo:
					effective_tps = base_optimized_tps * precision
				else:
					effective_tps = BASE_TPS * precision
				nbs_notes, num_layers = build_nbs_notes(
					notes_raw=notes_raw, 
					effective_tps=effective_tps, 
					no_duplicate_notes=no_duplicate_notes, 
					octave_shift=octave_shift,
					fit_range=not no_fit_range
				)
				song_length = nbs_notes[-1].tick
				logging.warning(f"Reduced precision to {precision} to fit song length within NBS limits. New effective TPS: {effective_tps:.2f}, new song length: {song_length} ticks.")
		else:
			logging.error(f"Song length exceeds NBS format limit. ({song_length} > 65535). Try lower TPS with --tps or manually edit the MIDI to shorten it.")

	# try to get title feom MIDI metadata, if not present, use filename (sanitized)
	song_name = os.path.splitext(os.path.basename(input_path))[0]
 
	song_name = sanitize_text(song_name)
	nbs_file = pynbs.new_file(song_name=song_name, tempo=effective_tps) 
	nbs_file.notes.extend(nbs_notes)

	for i in tqdm(range(num_layers), desc="Adding layers", unit="layers", delay=2):
		nbs_file.layers.append(pynbs.Layer(id=i, name=f"Layer {i}", volume=100, panning=0))
		if not polyphony == -1: # remove notes that exceed polyphony limit, keeping lowest layers
			nbs_file.notes = [n for n in nbs_file.notes if n.layer < polyphony]

	nbs_file.header.song_length = song_length
	nbs_file.header.song_layers = num_layers
 
	real_duration = song_length / effective_tps
 
	# Count how many notes happen on each individual tick to find the peak polyphony
	from collections import Counter
	notes_per_tick = Counter(n.tick for n in nbs_notes)
	max_notes_in_single_tick = max(notes_per_tick.values(), default=0)
 
	# Calculate estimated packet stats
	avg_packet_rate = len(nbs_notes) / real_duration
	peak_packet_rate = max_notes_in_single_tick * 20  # Map single tick capacity to a 1-second burst rate

	info = (
			f"  Song name:      {song_name}\n"
			f"  Notes:          {color_note_count(len(nbs_notes), {0: (0,255,100), 4000: (230,210,0), 8000:(255,100,0), 15000:(180,0,0)})}\n"
			f"  Layers:         {count_color_grad(num_layers, {1: (0, 255, 128), 12: (240,220,0), 40:(255,90,0), 80:(255,0,50)})}  (max polyphony)\n"
			f"  Duration:       {song_length} NBS ticks\n"
			f"  Real duration:  {format_duration(real_duration, ms=False)} ({real_duration:.2f}s)\n"
			f"  Note density:   {count_color_grad(round(len(nbs_notes) / real_duration ,2), {0.0: (0,255,128), 25:(240,220,0), 50:(255,90,0), 120:(255,0,50)})} notes per second\n"	
			f"  NBS tempo:      {effective_tps:.2f} TPS  (precision ×{precision}, effective grid: {effective_tps:.0f} tps)\n"
			f"  ---------------------------------------------------------\n"
			f"  Avg Packet Rate: {avg_packet_rate:.2f} packets/sec\n"
			f"  Peak Packet Rate: {peak_packet_rate} packets/sec (Max {max_notes_in_single_tick} notes/tick)\n"
			f"  ---------------------------------------------------------\n"
			f"  Octave shift:   {octave_shift}\n"
			f"  Source:         {os.path.abspath(input_path)}"
		)
	if test:
		print(f"Test mode:\n{info}")
		return  # Skip saving and exit early in test mode
	logging.debug(f"Building NBS file with {len(nbs_notes)} notes across {num_layers} layers, song length {song_length} ticks, effective TPS {effective_tps:.2f}")
	
 
	nbs_file.save(output_path)
	
	if not os.path.exists(output_path):
		logging.error(f"Failed to save NBS file to {output_path}")
		sys.exit(1)
	else:
		loaded_song = pynbs.read(output_path)  # Verify we can read the file we just wrote


		print(f"\nSaved: {output_path} ({comma_separate(os.path.getsize(output_path))} bytes)\n{info} ", file=sys.stderr)
		if tempo_modifier != 1.0:
			print(f"  Tempo modifier applied: {tempo_modifier:.2f}× (original tempo: {opening_bpm:.2f} BPM, modified tempo: {opening_bpm * tempo_modifier:.2f} BPM)", file=sys.stderr)
		if ignore_channels:
			print(f"  Ignored MIDI channels: {', '.join(map(str, ignore_channels))}", file=sys.stderr)
		if ignore_instruments:
			print(f"  Ignored MIDI instruments: {', '.join(map(str, ignore_instruments))}", file=sys.stderr)

		def diff_headers(original, loaded) -> str:
			parts = []
			for field in vars(original):
				orig_val = getattr(original, field)
				load_val = getattr(loaded, field)
				if orig_val != load_val:
					parts.append(
						f"{field}: {Fore.RED}{orig_val}{Style.RESET_ALL} → {Fore.GREEN}{load_val}{Style.RESET_ALL}"
					)
				else:
					parts.append(f"{Style.DIM}{field}: {orig_val}{Style.RESET_ALL}")
			return ", ".join(parts)

		if loaded_song.header != nbs_file.header:
			print("Warning: Header mismatch after saving and loading NBS file.", file=sys.stderr)
			print(diff_headers(nbs_file.header, loaded_song.header), file=sys.stderr)

def main():
	import argparse
	parser = argparse.ArgumentParser(
		description="Convert MIDI files into optimized Minecraft Note Block Studio (.nbs) sequences for 5x5 node block mode.",
		epilog='THE SOFTWARE IS PROVIDED "AS IS". THE AUTHOR IS NOT RESPONSIBLE FOR DATA LOSS,'
		'SYSTEM CRASHES, OR ANY SERVER-SIDE CONSEQUENCES INCLUDING KICKS OR BANS.'
		'USE AT YOUR OWN RISK.'
	)
	parser.add_argument("input", nargs="?",  help="Input .mid file")
	parser.add_argument("output", nargs="?", help="Output .nbs file (Defaults to input name)")
	parser.add_argument(
		"--grid", "-g", type=int, choices=[1, 2, 4, 8, 16], default=4,
		help="Tick grid resolution - higher values place notes more precisely. (default: 4; try 8 for complex MIDIs, but may cause lag on servers)"
	)
	parser.add_argument(
		"--transpose", "-t", type=int, default=0,
		help="Transpose notes by semitones before conversion (default: 0)"
	)
	parser.add_argument(
		"--debug", "-d", action="store_true",
		help="Save tempo-normalized MIDI to <stem>_normalized.mid in temp directory and verify NBS header after saving"
	)
	parser.add_argument(
		"--skip-instruments", "-I", nargs="+", default=[],
		help="MIDI instrument IDs to skip. Accepts ranges, e.g. -I 117-120 for percussive, 121-128 for SFX. (default: none)"
	)
	parser.add_argument(
		"--skip-channels", "-C", nargs="+", default=[],
		help="MIDI channels to skip.  Accepts ranges, e.g. -C 10 for standard percussion channel. (default: none)"
	)
	parser.add_argument(
		"--unique-notes", "-u", action="store_true",
		help="Remove notes that appear in multiple layers at the exact same tick (keeps one copy per tick per pitch)."
	)
	parser.add_argument(
		"--octave-fit", "-o", type=int, default=1, choices=[1,2],
		help="How many octaves to search when fitting a note into Minecraft's playable range (F#3–F#5). (default: 1)"
	)
	parser.add_argument(
		"--auto-tempo", "-a", action="store_true",
		help="Find the best tempo for the song automatically"
	)
	parser.add_argument(
		"--yes", "-y", action="store_true",
		help="Skip confirmation prompt"
	)
	parser.add_argument(
		"--test", action="store_true",
		help="Run tests, do not save output file"
	)
	parser.add_argument(
		"--no-cache", action="store_true",
		help="Disable caching normalized MIDI files"
	)
	parser.add_argument(
		"--voices", "-v", type=int, default=5,
		help="Max simultaneous notes (polyphony). -1 for unlimited. Lower values reduce lag in 5x5 note block mode. (default: 5)"
	)
	parser.add_argument(
		"--speed", "-s", type=float, default=1.0,
		help="Playback speed multiplier. 2.0 = double speed, 0.5 = half speed. Ignored if --auto-tempo is used. (default: 1.0)"
	)
	parser.add_argument(
		"--sustain", action="store_true",
		help="Repeat sustained notes for supporting instruments until a note-off event occurs. [WARNING: Using this option will drastically increase packet-per-second traffic and you may be kicked. Please only use it in single-player worlds.]"
	)
	parser.add_argument(
		"--pitch-bend", action="store_true",
		help="Enable microtonal pitch wheel shifts on sustained instruments. (Requires --sustain)"
	)
	parser.add_argument(
		"--tps", type=float, default=None,
		help="Override the ticks-per-second value written to the NBS header. Use when the auto-calculated tempo doesn't match your server's tick rate. (default: auto)"
	)
	parser.add_argument(
		"--raw-range", action="store_true",
		help="Disable automatic octave-shifting to fit notes into Minecraft's playable range. Out-of-range notes will be clamped or dropped."
	)
	args = parser.parse_args()
	if args.pitch_bend and not args.sustain: parser.error("--pitch-bend can only be used when --sustain is also enabled.")
 
	if args.debug: logging.basicConfig(level=logging.DEBUG)
  
	# check if input file exists
	if not os.path.isfile(args.input):
		logging.error(f"Error: Input file '{args.input}' does not exist.")
		sys.exit(1)
  
	# If mido can't load the file, the script doesn't need to continue
	try:
		mido.MidiFile(args.input)
	except Exception as e:
		logging.error(f"Error: Failed to load MIDI file '{args.input}'; {e}")
		sys.exit(1)
	
	output_path = args.output or os.path.splitext(args.input)[0] + ".nbs"
	if os.path.exists(output_path):
		if not args.yes:
			response = input(f"Output file '{output_path}' already exists. Overwrite? (y/n): ").strip().lower()
			if not response.startswith("y"):
				print("Aborting.")
				sys.exit(0)
	
	# allow range specification for ignore-instruments and ignore-channels, e.g. --ignore-channels 0-3 5 7-9
	def parse_ranges(items: list, one_based: bool = True) -> list:
		result = set()
		offset = 1 if one_based else 0
		for item in items:
			if '-' in item:
				start, end = item.split('-', 1)
				result.update(range(int(start) - offset, int(end) - offset + 1))
			else:
				result.add(int(item) - offset)
		return sorted(result)
	args.skip_instruments = parse_ranges(args.skip_instruments)
	args.skip_channels = parse_ranges(args.skip_channels)
	
	convert(input_path=args.input,
			output_path=output_path, 
			precision=args.grid, 
			transpose=args.transpose, 
			octave_shift=args.octave_fit,
			ignore_instruments=args.skip_instruments, 
			ignore_channels=args.skip_channels,
			no_duplicate_notes=args.unique_notes,
			auto_tempo=args.auto_tempo,
			no_cache=args.no_cache,
			test=args.test,
			polyphony=args.voices,
			tempo_modifier=args.speed,
			sustain=args.sustain,
			pitch_bend=args.pitch_bend,
			override_tps=args.tps,
			no_fit_range=args.raw_range
   )


if __name__ == "__main__":
	main()
