"""Shared B1C radio configuration validation, without importing the UI or UHD."""
import math
import re

THREAD_KEYS={'acquisition_threads','tracking_threads'}


def thread_settings(job):
    # Old user configs remain serial unless workers are explicitly selected.
    for key in THREAD_KEYS:
        value=float(job.get(key,1))
        if not math.isfinite(value) or not 1<=value<=63 or value!=int(value):
            raise ValueError(f'{key} must be an integer in 1..63')
        job[key]=int(value)


def validate_radio(job):
    job = dict(job)
    keys={'device','device_args','serial','center_frequency_hz','sample_rate_hz','bandwidth_hz','gain_db','clock_source','time_source',
          'signal','prn_list','doppler_min_hz','doppler_max_hz','doppler_step_hz','coherent_integration_ms',
          'if_hz','master_clock_rate_hz','rx_antenna','fine_step_hz','acquisition_threshold','queue_seconds','ui_port',
          'dll_bandwidth_hz','pll_bandwidth_hz','early_late_chips','position_period_ms','elevation_mask_deg'}
    thread_settings(job);keys|=THREAD_KEYS
    if set(job)!=keys:raise ValueError(f'Unknown/missing BDS radio settings: {sorted(set(job)^keys)}')
    if job['device']!='usrp_b210' or job['signal']!='BDS_B1C':raise ValueError('Only B210 / BDS_B1C is supported')
    for key in ('clock_source','time_source'):
        if job[key] not in ('internal','external'):raise ValueError(f'{key} = {job[key]!r} 无效；可选 internal（内部来源）或 external（外部来源）')
    if not job['device_args'] or not job['rx_antenna']:raise ValueError('BDS device and antenna must be selected')
    if job['serial'] and not re.fullmatch(r'[A-Za-z0-9_-]+',job['serial']):raise ValueError('Invalid B210 serial')
    if any(p.strip().split('=',1)[0]=='serial' for p in job['device_args'].split(',')):
        raise ValueError('Set the dedicated serial option; do not put serial in device_args')
    for k in keys-{'device','device_args','serial','clock_source','time_source','signal','prn_list','rx_antenna'}:
        job[k]=float(job[k])
        if not math.isfinite(job[k]):raise ValueError(f'Nonfinite {k}')
    fs=job['sample_rate_hz']
    if not 2046000<=fs<=1e8 or abs(fs*.01-round(fs*.01))>1e-7:raise ValueError('Invalid BDS sampling rate')
    if job['coherent_integration_ms']!=10:raise ValueError('Online tracking/navigation requires 10 ms code epochs')
    if not 1024<=job['ui_port']<=65535 or job['ui_port']!=int(job['ui_port']):raise ValueError('Invalid ui_port')
    if not .1<=job['queue_seconds']<=60 or fs*job['queue_seconds']*8>2*1024**3:raise ValueError('RX queue must be .1..60 s and at most 2 GiB')
    if not 0<job['pll_bandwidth_hz']<=18 or not 0<job['dll_bandwidth_hz']<=10 or not 0<job['early_late_chips']<.5:raise ValueError('Invalid tracking loop settings')
    if not .01<=job['position_period_ms']<=10000 or abs(fs*job['position_period_ms']/1000-round(fs*job['position_period_ms']/1000))>1e-7:raise ValueError('Invalid position period')
    if not -90<=job['elevation_mask_deg']<90 or not 0<job['bandwidth_hz']<=56e6 or not 0<=job['gain_db']<=76:raise ValueError('Invalid RF/position settings')
    if not 70e6<=job['center_frequency_hz']<=6e9 or not 5e6<=job['master_clock_rate_hz']<=61.44e6:raise ValueError('Invalid B210 frequency/master clock')
    coarse,fine=job['doppler_step_hz'],job['fine_step_hz']
    if coarse<=0 or fine<=0 or not 1<=coarse/fine<=1000 or abs(coarse/fine-round(coarse/fine))>1e-7 or job['doppler_max_hz']<job['doppler_min_hz'] or (job['doppler_max_hz']-job['doppler_min_hz'])/coarse>20000 or abs((job['doppler_max_hz']-job['doppler_min_hz'])/coarse-round((job['doppler_max_hz']-job['doppler_min_hz'])/coarse))>1e-7:raise ValueError('Invalid Doppler search grid')
    if job['acquisition_threshold']<=0 or any(abs(job['if_hz']+job[k])+coarse>=fs/2 for k in ('doppler_min_hz','doppler_max_hz')):raise ValueError('Invalid acquisition threshold or aliased search frequency')
    prns=[]
    for item in job['prn_list'].split(','):
        if not re.fullmatch(r'[0-9]+(?:-[0-9]+)?',item):raise ValueError('Invalid PRN list')
        a,b=map(int,item.split('-')) if '-' in item else (int(item),int(item))
        if not 1<=a<=b<=63:raise ValueError('PRNs must be 1..63')
        prns.extend(range(a,b+1))
    if len(set(prns))!=len(prns):raise ValueError('Duplicate PRNs')
    job['ui_port']=int(job['ui_port']);thread_settings(job);return job
