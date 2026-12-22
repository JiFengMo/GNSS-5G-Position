"""Local coordinates with the same WGS84 ellipsoid as bds_b1c_ecef_to_geodetic.

Angles in degrees, ellipsoidal height in metres. Rotation is from ECEF to
east, north, up. No map projection, geoid or external correction is applied.
"""
from __future__ import annotations
import math

import numpy as np

A = 6378137.
F = 1./298.257223563
E2 = F*(2.-F)


def vector(value):
    v = np.asarray(value,dtype=np.float64)
    if v.shape!=(3,) or not np.all(np.isfinite(v)):
        raise ValueError("expected a finite 3-vector")
    return v


def ecef(llh):
    lat,lon,h = vector(llh)
    if not (-90<=lat<=90 and -180<=lon<=180 and -100000<h<1e8):
        raise ValueError("invalid latitude, longitude or height")
    p,l = math.radians(lat),math.radians(lon)
    s,c = math.sin(p),math.cos(p)
    n = A/math.sqrt(1.-E2*s*s)
    return np.array([(n+h)*c*math.cos(l),(n+h)*c*math.sin(l),(n*(1.-E2)+h)*s])


def geodetic(xyz):
    x,y,z = vector(xyz)
    r = math.hypot(x,y)
    if math.hypot(r,z)<A*.9:
        raise ValueError("invalid terrestrial position")
    if r<1e-9:
        return np.array([math.copysign(90.,z),0.,abs(z)-A*(1.-F)])
    p = math.atan2(z,r*(1.-E2))
    for _ in range(15):
        n = A/math.sqrt(1.-E2*math.sin(p)**2)
        new = math.atan2(z+E2*n*math.sin(p),r)
        if abs(new-p)<1e-15:
            p = new
            break
        p = new
    h = r*math.cos(p)+z*math.sin(p)-A*math.sqrt(1.-E2*math.sin(p)**2)
    return np.array([math.degrees(p),math.degrees(math.atan2(y,x)),h])


class Origin:
    def __init__(self, llh):
        self.llh = vector(llh)
        self.xyz = ecef(self.llh)
        p,l = np.radians(self.llh[:2])
        sp,cp,sl,cl = math.sin(p),math.cos(p),math.sin(l),math.cos(l)
        self.rotation = np.array([[-sl,cl,0.],[-sp*cl,-sp*sl,cp],[cp*cl,cp*sl,sp]])

    def to_enu(self, xyz):
        return (np.asarray(xyz,dtype=float)-self.xyz)@self.rotation.T

    def to_ecef(self, enu):
        return self.xyz+np.asarray(enu,dtype=float)@self.rotation


def lever_arm(body_flu, attitude):
    """GNSS to 5G in forward/left/up, heading from north clockwise, pitch nose up,
    roll right wing down. No attitude is guessed from the trajectory.
    """
    heading,pitch,roll = np.radians(vector(attitude))
    if abs(pitch)>math.pi/2 or abs(roll)>math.pi:
        raise ValueError("invalid attitude")
    forward = np.array([math.sin(heading)*math.cos(pitch),math.cos(heading)*math.cos(pitch),math.sin(pitch)])
    left = np.array([-math.cos(heading),math.sin(heading),0.])
    up = np.cross(forward,left)
    basis = np.array([forward,math.cos(roll)*left+math.sin(roll)*up,
                      -math.sin(roll)*left+math.cos(roll)*up])
    return vector(body_flu)@basis
