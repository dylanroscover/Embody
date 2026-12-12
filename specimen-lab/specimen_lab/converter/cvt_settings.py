"""per-look converter settings: their defaults, what each kind's output depends on (the settings hash input) and the
glsl uniforms they set. stdlib only, no td: runs in worker threads."""

_BOTH = ('video', 'still')
# the sharpen amounts per preset. dejag is 0 in every preset (it misses its
# target at shallow angles and costs oblique detail); the par stays for custom
_AMOUNTS = {
    'subtle': {'uEdgeAmt': 0.1, 'uTexAmt': 0.2, 'uDejag': 0.0, 'uFlat': 0.0, 'uDarkOver': 0.0, 'uShadowFade': 0.1},
    'standard': {'uEdgeAmt': 0.2, 'uTexAmt': 0.4, 'uDejag': 0.0, 'uFlat': 0.25, 'uDarkOver': 0.02, 'uShadowFade': 0.08},
    'strong': {'uEdgeAmt': 0.35, 'uTexAmt': 0.7, 'uDejag': 0.0, 'uFlat': 0.4, 'uDarkOver': 0.04, 'uShadowFade': 0.06},
}
# the preset-only rows: coherence, gates and coring
_GATES = {
    'subtle': {'uCoh': (0.3, 0.7), 'uEdgeGate': (3.0, 8.0), 'uTexGate': (4.0, 8.0), 'uRatioGate': (1.8, 2.6),
               'uCoring': 2.0},
    'standard': {'uCoh': (0.25, 0.6), 'uEdgeGate': (2.0, 6.0), 'uTexGate': (3.0, 7.0), 'uRatioGate': (2.0, 3.0),
                 'uCoring': 1.5},
    'strong': {'uCoh': (0.2, 0.5), 'uEdgeGate': (1.5, 5.0), 'uTexGate': (2.0, 5.0), 'uRatioGate': (2.2, 3.4),
               'uCoring': 1.0},
}
# the pars only custom reads, each standing in for one amount
CUSTOM = {'Edgeamount': 'uEdgeAmt', 'Textureamount': 'uTexAmt', 'Dejag': 'uDejag', 'Flatcleanup': 'uFlat',
          'Darkovershoot': 'uDarkOver', 'Shadowfade': 'uShadowFade'}
_DITHER_MODES = {'off': 0, '10bit': 1, '8bit': 2}
# Stillformat -> the png's bit depth, which is also verify_still's expect_bits
STILL_BITS = {'png16': 16, 'png8dither': 8}
# Codec -> what verify_video expects of the delivered file: ffprobe's codec name, and when given its profile and
# colour tags. td's own prores encoder writes the bt2020 matrix whatever its output colour space (measured 2026-11-21),
# so a prores look renders a 4444 xq file that cvt_media.encode_prores422 turns into a 422 bt709 one at the profile.
# standard zeroes the chain's 10-bit dither in flat darks: a dark test master came back 98.5 % flat (master 57 %),
# hq keeps it (2026-11-23)
_BT709 = {'matrix': 'bt709', 'primaries': 'bt709', 'transfer': 'bt709', 'range': 'tv'}
CODECS = {'notchlc': {'codec': 'notchlc', 'profile': '', 'color': None},
          'prores422': {'codec': 'prores', 'profile': 'Standard', 'color': _BT709},
          'prores422hq': {'codec': 'prores', 'profile': 'HQ', 'color': _BT709}}
_RHO = 1.5  # the structure tensor's smoothing, fixed by the design
BANDS_OPS = ('glsl_bands16', 'glsl_bands4', 'glsl_bands1')  # the wide deband's pyramid levels, coarse to fine

# name: (default, the kinds whose output it changes); the default's type is the value's type. custom's pars default
# to the standard column, so switching to custom starts from standard. stills get no flat cleanup and are one frame,
# so Flatcleanup and Ditheranimate are video-only
PER_LOOK = {
    'Notchquality': (1.0, ('video',)),
    'Codec': ('notchlc', ('video',)),
    # 60 or 60force (cvt_retime): every video is delivered at 60 fps (2026-11-05). 30 re-renders the 30 fps set, which
    # stays beside it (2026-11-06): the master as it is, named <name>_30fps.mov
    'Fps': ('60', ('video',)),
    'Stillformat': ('png16', ('still',)),
    'Debandenable': (1, _BOTH),
    'Debandthreshold': (6.0, _BOTH),
    'Debandradius': (24.0, _BOTH),
    'Debanditerations': (2, _BOTH),
    # one 8-bit level is 4 codes10 after the decode; codec noise widens the corridor the true value lies in by about 1
    # either side, so the wide deband may move a pixel by 3
    'Debandstep': (6.0, _BOTH),
    'Sharpenpreset': ('subtle', _BOTH),
    **{par: (_AMOUNTS['standard'][u], ('video',) if par == 'Flatcleanup' else _BOTH) for par, u in CUSTOM.items()},
    'Noisesigma': (0.0, _BOTH),
    'Dithermode': ('10bit', _BOTH),
    'Ditheramount': (1.0, _BOTH),
    'Ditheranimate': ('auto', ('video',)),
}


def resolved(values: dict, kind: str) -> dict:
    """the settings that change one kind's output: cvt_plan.settings_hash's input for (look, kind).

    values holds the look's effective PER_LOOK values, plus the global Panorama for a still. each is cast to its
    default's type, so a td toggle's True and 1 hash alike. the custom-only pars count only under custom, and
    Dithermode not for a png8dither still, which is always dithered at 8 bits.
    """
    out = {name: type(default)(values[name]) for name, (default, kinds) in PER_LOOK.items() if kind in kinds}
    if out.get('Fps') == '30':
        del out['Fps']  # the 30 fps set went out before Frame Rate existed: a 30 fps render hashes as it did
    if out.get('Codec') == 'notchlc':
        del out['Codec']  # every notchlc file went out before Codec existed: it hashes as it did
    elif 'Codec' in out:
        del out['Notchquality']  # notchlc's quality does not touch another codec's file
    if out['Sharpenpreset'] != 'custom':
        for name in CUSTOM:
            out.pop(name, None)
    if kind == 'still':
        if STILL_BITS[out['Stillformat']] == 8:
            del out['Dithermode']
        out['Panorama'] = str(values['Panorama'])
    return out


def uniforms(resolved: dict, kind: str, sigma_n: float, fps: float, dither_offset: float = 0.0) -> dict:
    """{op name: {uniform: value}} for the wide deband's three levels, glsl_deband, glsl_tensor and glsl_final.
    Debandenable switches both deband stages.

    resolved is resolved(values, kind). sigma_n is the clip's analyze()['noise_sigma10'], used while Noisesigma is 0
    (auto); fps is the output rate, 0 for a still. dither_offset (codes10) reaches only a png8dither still, in case
    td truncates its 16 to 8-bit conversion; notchlc rounds. vec2 uniforms are tuples and int uniforms ints.
    glsl_final follows its vectors-page order (ConverterExt._VECTORS) without uFrame,
    the frame index the renderer sets per frame.
    """
    preset = resolved['Sharpenpreset']
    # custom takes the standard column's gates. off keeps them too: glsl's smoothstep is undefined for equal edges,
    # and the shader multiplies its result even by an amount of 0
    column = 'standard' if preset in ('custom', 'off') else preset
    amounts = dict(_AMOUNTS[column])
    if preset == 'custom':
        amounts.update((u, resolved[par]) for par, u in CUSTOM.items() if kind in PER_LOOK[par][1])
    elif preset == 'off':
        amounts.update(uEdgeAmt=0.0, uTexAmt=0.0, uDejag=0.0, uFlat=0.0)
    still = kind == 'still'
    if still:
        amounts['uFlat'] = 0.0  # flat cleanup removes compression noise, and a lossless png carries none
    png8 = still and STILL_BITS[resolved['Stillformat']] == 8
    bands = {'uStep': resolved['Debandstep'] if resolved['Debandenable'] else 0.0}
    return {
        **{op: dict(bands) for op in BANDS_OPS},
        'glsl_deband': {'uEnable': float(resolved['Debandenable']), 'uThreshold': resolved['Debandthreshold'],
                        'uRadius': resolved['Debandradius'], 'uIterations': resolved['Debanditerations']},
        'glsl_tensor': {'uRho': _RHO},
        'glsl_final': {**amounts,
                       'uNoiseSigma': resolved['Noisesigma'] if resolved['Noisesigma'] > 0 else sigma_n,
                       **_GATES[column],
                       'uDitherMode': _DITHER_MODES['8bit'] if png8 else _DITHER_MODES[resolved['Dithermode']],
                       'uDitherAmp': resolved['Ditheramount'],
                       'uDitherAnimate': 0 if still else _animate(resolved['Ditheranimate'], fps),
                       'uDitherOffset': dither_offset if png8 else 0.0},
    }


def _animate(setting: str, fps: float) -> int:
    # design section 6: a new pattern every frame at 60 fps output, a static one at 30
    return {'static': 0, 'animated': 1, 'auto': int(fps >= 50)}[setting]
