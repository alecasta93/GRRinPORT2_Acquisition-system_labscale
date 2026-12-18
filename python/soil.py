"""Letture YL-69: ADC a 14 bit, nessuna conversione in umidità percentuale."""
import time

KEYS = ('soil1', 'soil2', 'soil3', 'soil4')
ADC_MAX = 16383
REFERENCE_V = 3.3  # Nominale: non è una misura della tensione del riferimento.


def decode(raw):
    if type(raw) is not int or not 0 <= raw <= ADC_MAX:
        return dict(raw=None, voltage=None, status='ERRORE_ADC')
    return dict(raw=raw, voltage=raw * REFERENCE_V / ADC_MAX, status='LETTO')


def snapshot(sample, now=None):
    """Non riproporre come attuali campioni MCU mancanti o vecchi."""
    now = time.monotonic() if now is None else now
    reason = 'ASSENTE' if sample is None else 'NON_AGGIORNATO'
    if sample is None or not 0 <= now - sample['at'] <= 6:
        return {key: dict(raw=None, voltage=None, status=reason) for key in KEYS}
    return {key: decode(value) for key, value in zip(KEYS, sample['values'])}


LABELS = ('B1 · Sedimento TQ', 'B2 · Zeolite 10% TS', 'B3 · Hydrochar 2% TS', 'B4 · Zeolite 10% TS + hydrochar 2% TS')

def monitoring(samples):
    """Nessuna conversione dei campioni nuovi, anche in presenza di vecchie curve."""
    return {key:dict(samples[key],fc_pct=None,
        calibration_status='MONITORAGGIO_ADC' if samples[key]['status']=='LETTO' else samples[key]['status'],
        label=LABELS[i]) for i,key in enumerate(KEYS)}
