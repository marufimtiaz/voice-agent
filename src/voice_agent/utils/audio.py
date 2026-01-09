import numpy as np
import scipy.signal
from typing import cast

def float32_to_int16(audio_float: np.ndarray) -> np.ndarray:
    """
    Convert float32 audio (-1.0 to 1.0) to int16.
    """
    # Clip values to stay within range
    audio_clipped = np.clip(audio_float, -1.0, 1.0)
    # Scale and cast to int16
    audio_int16 = (audio_clipped * 32767).astype(np.int16)
    return audio_int16

def int16_to_float32(audio_int16: np.ndarray) -> np.ndarray:
    """
    Convert int16 audio to float32 (-1.0 to 1.0).
    """
    # Normalize by dividing by max int16 value
    # We cast to float32 first to ensure floating point division
    return audio_int16.astype(np.float32) / 32768.0

def resample_audio(audio: np.ndarray, original_rate: int, target_rate: int) -> np.ndarray:
    """
    Resample audio array to match the target sample rate.
    Uses FFT-based resampling (scipy.signal.resample).
    """
    if original_rate == target_rate:
        return audio
    
    # Calculate new number of samples
    number_of_samples = round(len(audio) * float(target_rate) / original_rate)
    
    # Call scipy.signal.resample
    # Note: We do not pass 't', so it returns only the ndarray.
    # We use cast() to enforce this knowledge for the type checker.
    resampled = scipy.signal.resample(audio, number_of_samples)
    
    return cast(np.ndarray, resampled)