"""Calibrazione gravimetrica per sonda; nessuna equivalenza fra %UR e %CC."""
import copy
import math

def finite(x):return type(x) in (float,int) and math.isfinite(x)

def validate_curves(data):
    if not isinstance(data,dict) or set(data)!={'curves'}:raise ValueError('Configurazione sonde incompleta')
    c=copy.deepcopy(data)
    if not isinstance(c['curves'],list) or len(c['curves'])!=4:raise ValueError('Servono quattro calibrazioni')
    for curve in c['curves']:
        if not isinstance(curve,dict) or set(curve)!={'points','field_capacity_dry_pct','verified','label'}:raise ValueError('Curva non valida')
        if type(curve['verified']) is not bool or not isinstance(curve['label'],str) or len(curve['label'])>200:raise ValueError('Identificazione calibrazione non valida')
        fc=curve['field_capacity_dry_pct']
        if fc is not None and (not finite(fc) or not 0<fc<=1000):raise ValueError('Capacita di campo: % acqua su massa secca, positiva')
        points=curve['points']
        if not isinstance(points,list) or len(points)>100:raise ValueError('Massimo 100 punti per sonda')
        for p in points:
            if not isinstance(p,dict) or set(p)!={'adc','dry_pct'} or not finite(p['adc']) or not 0<=p['adc']<=16383 or not finite(p['dry_pct']) or not 0<=p['dry_pct']<=1000:raise ValueError('Punti: adc 0–16383 e dry_pct 0–1000')
        points.sort(key=lambda p:p['adc'])
        if len(points)>1:
            diffs=[b['dry_pct']-a['dry_pct'] for a,b in zip(points,points[1:])]
            if any(a['adc']==b['adc'] for a,b in zip(points,points[1:])) or not (all(d>0 for d in diffs) or all(d<0 for d in diffs)):raise ValueError('Curva non monotona o ADC duplicati: rivedere la taratura')
        if curve['verified'] and (fc is None or len(points)<3):raise ValueError('Verifica richiede CC misurata e almeno tre punti')
    return c

def convert(raw,curve):
    if raw is None:return None,'LETTURA_ASSENTE'
    if not curve['verified']:return None,'NON_CALIBRATA'
    pts=curve['points'];fc=curve['field_capacity_dry_pct']
    if not pts or not pts[0]['adc']<=raw<=pts[-1]['adc']:return None,'FUORI_CALIBRAZIONE'
    for a,b in zip(pts,pts[1:]):
        if a['adc']<=raw<=b['adc']:
            dry=a['dry_pct']+(raw-a['adc'])*(b['dry_pct']-a['dry_pct'])/(b['adc']-a['adc'])
            return 100*dry/fc,'OK'
    return None,'FUORI_CALIBRAZIONE'

def ready(config):
    low,high=config['water']['low_fc_pct'],config['water']['high_fc_pct']
    return all(c['verified'] and len(c['points'])>=3 and c['field_capacity_dry_pct'] and
               min(p['dry_pct'] for p in c['points'])/c['field_capacity_dry_pct']*100<=low and
               max(p['dry_pct'] for p in c['points'])/c['field_capacity_dry_pct']*100>=high for c in config['soil']['curves'])
