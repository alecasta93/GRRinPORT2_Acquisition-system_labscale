"""Fasce giornaliere Europe/Rome, senza recupero di impulsi persi."""
import copy
import math
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ZONE = ZoneInfo('Europe/Rome')
GUARD_S = 0
CHANNELS = ('air', 'water')
LABELS = {'air':'aria','water':'acqua'}

DEFAULTS = {
    'timezone': 'Europe/Rome',
    'air': {'slots': [], 'pulse_s': 3, 'flow_l_min': None, 'pressure_bar': 2.0},
    'water': {'slots': [], 'pulse_s': 2, 'flow_l_min': None, 'strategy':'schedule', 'low_fc_pct':40., 'high_fc_pct':85., 'start_delay_s':2.},
    'alarms': {'temperature_enabled': True, 'temperature_min': 25.0,
               'temperature_max': 40.0, 'hysteresis_c': 0.5,
               'delta_enabled': False, 'delta_min': None, 'delta_max': None,
               'ambient_min': None, 'delay_s': 60, 'reminder_min': 60,
               'disk_min_mb': 200, 'soil_expected': True},
    'soil': {'curves':[{'points':[], 'field_capacity_dry_pct':None, 'verified':False, 'label':''} for _ in range(4)]},
    'report_time': '20:00',
    'tunnel_enabled': False,
}

def number(value, name, low, high, optional=False):
    if value is None and optional:
        return None
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError('%s: valore fra %s e %s' % (name, low, high))
    return float(value)

def seconds(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{2}:\d{2}(:\d{2})?', value):
        raise ValueError('Orario nel formato HH:MM oppure HH:MM:SS')
    parts = list(map(int, value.split(':')))
    h, m, s = (parts + [0])[:3]
    if h > 23 or m > 59 or s > 59:
        raise ValueError('Orario non valido')
    return h * 3600 + m * 60 + s

def validate(data):
    if not isinstance(data, dict) or set(data) != set(DEFAULTS):
        raise ValueError('Configurazione incompleta o campi sconosciuti')
    c = copy.deepcopy(data)
    if c['timezone'] != 'Europe/Rome':
        raise ValueError('Fuso orario previsto: Europe/Rome')
    intervals = []
    for channel in CHANNELS:
        x = c[channel]
        expected = {'slots', 'pulse_s', 'flow_l_min'} | ({'pressure_bar'} if channel == 'air' else set())
        if channel=='water':expected|={'strategy','low_fc_pct','high_fc_pct','start_delay_s'}
        if not isinstance(x, dict) or set(x) != expected:
            raise ValueError('Parametri %s non validi' % channel)
        if type(x['pulse_s']) is not int or x['pulse_s'] < 1:
            raise ValueError('Impulso %s: intero positivo in secondi' % channel)
        x['flow_l_min'] = number(x['flow_l_min'], 'Portata '+channel, 0.001, 1000, optional=True)
        if channel == 'air':
            x['pressure_bar'] = number(x['pressure_bar'], 'Pressione annotata', 0, 10, optional=True)
        if channel=='water':
            if x['strategy'] != 'schedule':raise ValueError('Questa versione usa solo fasce orarie: le sonde ADC non comandano la pompa')
            x['low_fc_pct']=number(x['low_fc_pct'],'Avvio %CC',1,99)
            x['high_fc_pct']=number(x['high_fc_pct'],'Arresto %CC',2,100)
            x['start_delay_s']=number(x['start_delay_s'],'Persistenza avvio acqua',0,120)
            if x['low_fc_pct']>=x['high_fc_pct']:raise ValueError('Soglie irrigazione non ordinate')
        if not isinstance(x['slots'], list) or len(x['slots']) > 144:
            raise ValueError('Massimo 144 fasce giornaliere per uscita')
        for i, slot in enumerate(x['slots']):
            if not isinstance(slot, dict) or set(slot) != {'on', 'off'}:
                raise ValueError('Ogni fascia richiede on e off')
            a, b = seconds(slot['on']), seconds(slot['off'])
            duration = (b-a) % 86400
            if duration == 0:
                raise ValueError('Fascia %s #%d: durata intero positivo in secondi (massimo firmware)' % (LABELS[channel], i+1))
            # Due copie risolvono anche intervalli che attraversano mezzanotte.
            intervals.extend((a+d, a+duration+d, channel, i) for d in (-86400, 0, 86400))
    for i, a in enumerate(intervals):
        for b in intervals[i+1:]:
            if a[2:] == b[2:]:
                continue
            if max(a[0], b[0]) < min(a[1]+GUARD_S, b[1]+GUARD_S):
                raise ValueError('Fasce incompatibili: %s #%d e %s #%d. Nessuna sovrapposizione consentita.' % (LABELS[a[2]], a[3]+1, LABELS[b[2]], b[3]+1))
    from moisture import validate_curves
    c['soil']=validate_curves(c['soil'])
    alarms = c['alarms']
    if not isinstance(alarms, dict) or set(alarms) != set(DEFAULTS['alarms']):
        raise ValueError('Configurazione allarmi incompleta')
    for key in ('temperature_enabled', 'delta_enabled', 'soil_expected'):
        if type(alarms[key]) is not bool:
            raise ValueError('Opzione allarmi non valida: '+key)
    for key in ('temperature_min', 'temperature_max', 'delta_min', 'delta_max', 'ambient_min'):
        alarms[key] = number(alarms[key], key, -100, 125, optional=key in ('delta_min', 'delta_max', 'ambient_min'))
    if alarms['temperature_min'] >= alarms['temperature_max']:
        raise ValueError('Minimo temperatura deve essere inferiore al massimo')
    if alarms['delta_enabled'] and (alarms['delta_min'] is None or alarms['delta_max'] is None or alarms['delta_min'] >= alarms['delta_max']):
        raise ValueError('Inserisci minimo e massimo del delta, in ordine crescente')
    for key, low, high in [('hysteresis_c', 0, 5), ('delay_s', 5, 3600), ('reminder_min', 5, 1440), ('disk_min_mb', 50, 100000)]:
        alarms[key] = number(alarms[key], key, low, high)
    if alarms['temperature_enabled'] and alarms['hysteresis_c']*2 >= alarms['temperature_max']-alarms['temperature_min']:
        raise ValueError('Isteresi troppo ampia rispetto all’intervallo di temperatura')
    if alarms['delta_enabled'] and alarms['hysteresis_c']*2 >= alarms['delta_max']-alarms['delta_min']:
        raise ValueError('Isteresi troppo ampia rispetto all’intervallo del delta')
    if type(c['tunnel_enabled']) is not bool:
        raise ValueError('Opzione tunnel non valida')
    if not re.fullmatch(r'\d{2}:\d{2}', str(c['report_time'])):
        raise ValueError('Orario riepilogo HH:MM')
    seconds(c['report_time'])
    return c

def windows(slot, now):
    """Ritorna l'intervallo corrente come epoch UTC e un ID civile univoco.

    Nell'ora autunnale ripetuta si usa solo la prima occorrenza; fasce
    nell'ora primaverile inesistente vengono saltate, mai recuperate.
    """
    local = datetime.fromtimestamp(now, ZONE)
    a, b = seconds(slot['on']), seconds(slot['off'])
    for days in (-1, 0, 1):
        date = local.date() + timedelta(days=days)
        midnight = datetime.combine(date, datetime.min.time())
        start_naive = midnight + timedelta(seconds=a)
        end_naive = midnight + timedelta(seconds=b + (86400 if b < a else 0))
        start = start_naive.replace(tzinfo=ZONE, fold=0)
        end = end_naive.replace(tzinfo=ZONE, fold=0)
        if datetime.fromtimestamp(start.timestamp(), ZONE).replace(tzinfo=None) != start_naive:
            continue
        if datetime.fromtimestamp(end.timestamp(), ZONE).replace(tzinfo=None) != end_naive:
            continue
        first, last = start.timestamp(), end.timestamp()
        if last <= first:
            continue
        yield first, last, date.isoformat()+':'+slot['on']

def occurrence(slot, now):
    return next((x for x in windows(slot, now) if x[0] <= now < x[1]), None)


def migrate(data):
    """Aggiunge soltanto i nuovi campi: non riabilita le uscite."""
    c=copy.deepcopy(data)
    if 'soil' not in c:c['soil']=copy.deepcopy(DEFAULTS['soil'])
    for key in ('strategy','low_fc_pct','high_fc_pct','start_delay_s'):
        c['water'].setdefault(key,copy.deepcopy(DEFAULTS['water'][key]))
    # Le vecchie soglie restano come metadati inerti, mai come strategia attiva.
    c['water']['strategy']='schedule'
    try:
        return validate(c)
    except ValueError as exc:
        if 'Fasce incompatibili' not in str(exc):raise
        # In passato le fasce acqua potevano essere ignorate dal setpoint.
        # Non abilitarle in conflitto con l'aria: il Runtime conserva l'originale.
        c['air']['slots']=[];c['water']['slots']=[]
        return validate(c)
