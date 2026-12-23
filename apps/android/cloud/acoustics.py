"""Single-channel, delayed weighted prediction error in the STFT domain."""

import numpy as np


def dereverb(x, mix=0.75):
    if len(x) < 32000 or not x.any():
        return x
    size, hop, taps, delay = 512, 128, 10, 4
    window = np.hanning(size)
    padded = np.pad(x, (size, size))
    frames = np.lib.stride_tricks.sliding_window_view(padded, size)[::hop]
    y = np.fft.rfft(frames * window).T.copy()
    history = np.pad(y, ((0, 0), (delay + taps - 1, 0)))
    past = np.lib.stride_tricks.sliding_window_view(history, taps, axis=1)[
        :, : y.shape[1]
    ].copy()
    output = y
    for _ in range(2):
        power = abs(output) ** 2
        # Bound the weight of silent frames so late echoes are not fitted as silence.
        inv = 1 / np.maximum(power, 1e-8 + power.max(axis=1, keepdims=True) * 0.03)
        weighted = (past.conj() * inv[..., None]).swapaxes(1, 2)
        corr = weighted @ past
        ridge = np.eye(taps) * (
            1e-7 + np.trace(corr, axis1=1, axis2=2).real[:, None, None] * 1e-5
        )
        weights = np.linalg.solve(corr + ridge, weighted @ y[..., None])
        output = y - (past @ weights)[..., 0]
    enhanced = np.fft.irfft(output.T) * window
    result = np.zeros_like(padded)
    for i in range(0, size, hop):
        flat = enhanced[i // hop :: size // hop].ravel()
        result[i : i + len(flat)] += flat
    result = result[size:-size] / (window @ window / hop)
    return ((1 - mix) * x + mix * result).astype(np.float32)
