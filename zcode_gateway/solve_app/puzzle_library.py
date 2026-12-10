"""Persistent library of Aliyun image-puzzle captchas, keyed by the images themselves.

Key  = sha256(background bytes) + sha256(piece bytes)   (exact; same scene with a different missing
       object has a different piece, so it is a different puzzle).
Fallback = perceptual average-hash of both images, so a re-encoded copy of the same puzzle still hits.

Each puzzle is one folder  <root>/<key32>/  with  record.json, bg.png, piece.png.
record.json keeps: solved (bool) + hole_center_pct (verified by the server: T001), failed_pcts (positions the
server rejected with F015), and a reasoning log (object the piece depicts, pre-grab / held-state estimates,
verdict codes). Positions are stored as a FRACTION OF IMAGE WIDTH, so they survive CSS-scale changes.
No locking is needed: every puzzle has its own folder and writes are atomic (tmp file + rename).
"""
import hashlib, io, json, os, time

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

PERCEPTUAL_MAX_BITS = 8   # max Hamming distance (of 64 bits) per image for a perceptual hit.
                           # 4 was too strict: re-renders of the same scene (same gap,
                           # noise-dithered background) missed the cache and were re-solved
                           # by the AI — 11 "seen before -> AI call" in one 30-worker window.


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _ahash(b):
    """64-bit average hash (hex) of the image's luminance; '' when PIL is unavailable."""
    if Image is None:
        return ''
    try:
        im = Image.open(io.BytesIO(b)).convert('RGBA')
        bg = Image.new('RGBA', im.size, (255, 255, 255, 255)); bg.alpha_composite(im)
        px = list(bg.convert('L').resize((8, 8)).getdata()); avg = sum(px) / 64.0
        return '%016x' % int(''.join('1' if p > avg else '0' for p in px), 2)
    except Exception:
        return ''


def _ham(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count('1') if a and b else 64


class PuzzleLibrary:
    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def key(self, bg, piece):
        return hashlib.sha256((_sha(bg) + ':' + _sha(piece)).encode()).hexdigest()[:32]

    def _path(self, key):
        return os.path.join(self.root, key, 'record.json')

    def _read(self, key):
        try:
            with open(self._path(key), encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return None

    def _write(self, rec, bg=None, piece=None):
        d = os.path.join(self.root, rec['key']); os.makedirs(d, exist_ok=True)
        for name, data in (('bg.png', bg), ('piece.png', piece)):
            if data and not os.path.exists(os.path.join(d, name)):
                with open(os.path.join(d, name), 'wb') as f:
                    f.write(data)
        tmp = self._path(rec['key']) + '.tmp.%d' % os.getpid()
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(rec, f, indent=1)
        os.replace(tmp, self._path(rec['key']))

    def lookup(self, bg, piece):
        """Exact key first, then perceptual match. Returns the record dict or None."""
        k = self.key(bg, piece)
        rec = self._read(k)
        if rec:
            rec['_match'] = 'exact'
            return rec
        bh, ph = _ahash(bg), _ahash(piece)
        if not (bh and ph):
            return None
        try:
            for name in os.listdir(self.root):
                r = self._read(name)
                if r and _ham(r.get('bg_ahash', ''), bh) <= PERCEPTUAL_MAX_BITS and _ham(r.get('piece_ahash', ''), ph) <= PERCEPTUAL_MAX_BITS:
                    r['_match'] = 'perceptual'
                    return r
        except Exception:
            pass
        return None

    def _get_or_new(self, bg, piece):
        rec = self.lookup(bg, piece)
        if rec:
            rec.pop('_match', None)
            return rec
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        return {'key': self.key(bg, piece), 'bg_sha256': _sha(bg), 'piece_sha256': _sha(piece),
                'bg_ahash': _ahash(bg), 'piece_ahash': _ahash(piece), 'solved': False, 'hole_center_pct': None,
                'solved_count': 0, 'failed_pcts': [], 'reasoning': [], 'hits': 0, 'first_seen': now}

    def touch(self, bg, piece):
        rec = self._get_or_new(bg, piece)
        rec['hits'] = int(rec.get('hits', 0)) + 1; rec['last_seen'] = time.strftime('%Y-%m-%d %H:%M:%S')
        self._write(rec, bg, piece)

    def record_solved(self, bg, piece, hole_pct, reasoning=None):
        rec = self._get_or_new(bg, piece)
        rec['solved'] = True; rec['hole_center_pct'] = round(float(hole_pct), 3)
        rec['solved_count'] = int(rec.get('solved_count', 0)) + 1
        rec['reasoning'].append(dict(reasoning or {}, ts=time.strftime('%Y-%m-%d %H:%M:%S'), outcome='T001', hole_pct=round(float(hole_pct), 2)))
        rec['reasoning'] = rec['reasoning'][-12:]
        self._write(rec, bg, piece)

    def record_failed(self, bg, piece, hole_pct, code='', reasoning=None):
        rec = self._get_or_new(bg, piece)
        p = round(float(hole_pct), 2)
        # A failed drag NEAR a verified answer is drag jitter, not a wrong spot:
        # never add it to failed_pcts (it would poison the verified candidate in
        # the known-bad filter). Only record misses that are genuinely elsewhere.
        verified = rec.get('hole_center_pct') if rec.get('solved') else None
        if verified is not None and abs(p - verified) <= 1.5:
            pass
        elif all(abs(p - q) > 0.5 for q in rec['failed_pcts']):
            rec['failed_pcts'].append(p)
        # Only risk-control verdicts could theoretically impugn a human label —
        # and even they do not judge POSITION (F001 rejects the browser, not the
        # spot). A drag that landed near the human label and failed means the
        # DRAG MATH (slope/dead-zone) erred, not the label. Disputing on F015
        # quarantined 60/82 manual solves and made the solver re-guess puzzles a
        # human had already answered. Human labels are only disputed by a
        # POSITION verdict from a DIFFERENT human label, never by machine drags.
        if (code == 'F015' and rec.get('human_labels')
                and len(rec['human_labels']) >= 2):
            pcts = sorted(l['pct'] for l in rec['human_labels'])
            spread = pcts[-1] - pcts[0]
            if spread > 10.0:   # humans themselves disagreed widely
                rec['human_disputed'] = True
        # A SERVER-VERIFIED pass is ground truth and is NEVER revoked by a later
        # failed drag. The server's acceptance window is 1-3px wide (measured:
        # one puzzle passed AND failed at the same recorded 76.50%), so a retry
        # that lands 1.5% away is the DRAG MATH jittering, not a wrong answer.
        # The old rule here (solved=False on a near miss) wiped 36 of 57
        # verified solves and made the solver re-guess puzzles a human had
        # already passed. Keep the solve; record the miss so the drag offset is
        # visible; bump solved_count only on real passes (record_solved).
        if rec.get('solved') and rec.get('hole_center_pct') is not None and abs(p - rec['hole_center_pct']) <= 1.5:
            rec.setdefault('near_misses', []).append(p)
            rec['near_misses'] = rec['near_misses'][-8:]   # drag-jitter evidence, not a dispute
        rec['reasoning'].append(dict(reasoning or {}, ts=time.strftime('%Y-%m-%d %H:%M:%S'), outcome=code or 'failed', hole_pct=p))
        rec['reasoning'] = rec['reasoning'][-12:]
        self._write(rec, bg, piece)

    def record_human(self, bg, piece, hole_pct, source='human-trainer'):
        """A human-placed position (NOT server-verified). Kept apart from `solved`; the median of up to 6 labels is
        `human_pct`. The solver trusts it until the server rejects it (then `human_disputed`)."""
        rec = self._get_or_new(bg, piece)
        labs = rec.setdefault('human_labels', [])
        labs.append({'pct': round(float(hole_pct), 2), 'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'source': source})
        del labs[:-6]
        pcts = sorted(l['pct'] for l in labs)
        rec['human_pct'] = pcts[len(pcts) // 2]; rec['human_disputed'] = False
        self._write(rec, bg, piece)

    def record_knowledge(self, bg, piece, kn):
        """Attach/refresh a mined knowledge block {object, scene, ai_pct, mined_at, source}.
        Re-reads the record first (a solve/fail may have landed while describing) and writes atomically."""
        rec = self._get_or_new(bg, piece)
        rec['knowledge'] = dict(kn)
        self._write(rec, bg, piece)
        return rec

    def mark_stale(self, bg, piece):
        """A verified answer was REJECTED at its own position (replay landed within
        ~1px and got F015). z.ai re-randomizes the hole on the same background
        between sessions, so the stored answer no longer describes this session's
        gap. Mark it stale with a timestamp; the solver skips the replay for
        STALE_COOLDOWN and lets the AI try. The answer is kept — the hole can
        revert — it is only benched, never deleted."""
        rec = self._get_or_new(bg, piece)
        rec['stale_at'] = time.time()
        self._write(rec, bg, piece)

    def record_replay(self, rec):
        """A stored answer was dragged again. Counts replays so the solver can cap
        them (library_max_replays): a rejected-at-own-position answer that keeps
        being replayed is the zombie loop that produced 2,371 F015s vs 352 solves."""
        if not rec:
            return rec
        rec['replay_count'] = int(rec.get('replay_count') or 0) + 1
        self._write(rec)
        return rec

    def is_stale(self, rec, cooldown_s):
        """True while a verified answer is inside its stale cooldown."""
        return bool(rec) and (time.time() - float(rec.get('stale_at') or 0)) < cooldown_s

    def rebuild_atlas_index(self, out_path=None, logger=None):
        """Recompute the scene atlas index (docs/captcha-atlas-index.json): scene groups,
        trusted positions and the global bias correction. Cheap (reads all record.json)."""
        recs = []
        for name in os.listdir(self.root):
            r = self._read(name)
            if r:
                recs.append(r)

        def _trusted(r):
            if r.get('solved') and r.get('hole_center_pct') is not None:
                return r['hole_center_pct'], 'server'
            if r.get('human_pct') is not None and not r.get('human_disputed'):
                return r['human_pct'], 'human'
            return None, None

        groups = {}
        deltas = []
        for r in recs:
            kn = r.get('knowledge') or {}
            tp, src = _trusted(r)
            # SELF-EVOLUTION: every (ai_pct, trusted) pair feeds the bias, whether or
            # not the record has a scene. Integer-path pairs carry no scene (no
            # describe call), so requiring one silently dropped them all.
            if tp is not None and kn.get('ai_pct') is not None:
                deltas.append(round(kn['ai_pct'] - tp, 2))
            if not kn.get('scene'):
                continue
            e = {'key': r['key'], 'object': kn.get('object'), 'scene': kn.get('scene'),
                 'ai_pct': kn.get('ai_pct'), 'trusted_pct': tp, 'src': src}
            words = [w for w in __import__('re').findall(r'[a-z]{3,}', (kn.get('scene') or '').lower())
                     if w not in ('with', 'and', 'the', 'that', 'from', 'into')][:2]
            g = ' '.join(words) if words else (kn.get('scene') or 'unknown')[:24]
            groups.setdefault(g, []).append(e)
        corr = round(sorted(deltas)[len(deltas) // 2], 2) if deltas else 0.0
        index = {'built_at': time.strftime('%Y-%m-%d %H:%M:%S'), 'bias_correction_pct': corr,
                 'n_bias': len(deltas),
                 'scenes': {g: v for g, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))}}
        if out_path:
            try:
                d = os.path.dirname(out_path)
                if d:
                    os.makedirs(d, exist_ok=True)
                tmp = out_path + f'.tmp.{os.getpid()}'
                with open(tmp, 'w') as f:
                    json.dump(index, f, indent=1)
                os.replace(tmp, out_path)
                if logger:
                    logger.info(f"    Atlas index rebuilt: {len(groups)} scene groups, bias {corr:+.2f}% (n={len(deltas)})")
            except Exception as e:
                if logger:
                    logger.info(f"    Atlas index rebuild failed ({type(e).__name__}: {e})")
        return index

    def stats(self):
        n = solved = labeled = 0
        for name in os.listdir(self.root):
            r = self._read(name)
            if r:
                n += 1; solved += bool(r.get('solved')); labeled += r.get('human_pct') is not None
        return {'puzzles': n, 'solved': solved, 'labeled': labeled}
