#pragma once
// Private ENU observation solver. All distances, including clock bias, are metres.
#include <algorithm>
#include <array>
#include <cmath>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

namespace navigation {
// Up to 3 position coordinates and 3 receiver clock biases with their rates.
using Vector = std::array<double,12>;
using Matrix = std::array<Vector,12>;
using Point = std::array<double,3>;
struct Configuration {
    int dims=3;
    double up=0, acceleration=1, clockAcceleration=1, velocitySd=10, driftSd=100, resetSeconds=2;
    std::string clocks="C";
    int size() const {return dims+int(clocks.size());}
};
struct Observation {
    std::string id;
    Point source{};
    bool satellite=true;
    char system='C';
    double value=0,sd=1;
};
using Observations = std::vector<Observation>;
struct Estimate {
    Vector state{};
    Matrix covariance{};
    std::string status="uninitialized";
    int iterations=0;
    bool valid() const {return status=="ok" || status=="initialized" || status=="updated";}
};
struct Equation {
    Vector h{};
    double residual=0;
};
inline Point location(const Configuration& c,const Vector& x) {
    return {x[0],x[1],c.dims==3?x[2]:c.up};
}
inline double dot(const Vector& a,const Vector& b,int n) {
    double x=0;
    for(int i=0;i<n;i++) x+=a[i]*b[i];
    return x;
}
inline bool equation(const Configuration& c,const Vector& x,const Observation& z,Equation& eq) {
    auto p=location(c,x);
    for(int j=0;j<3;j++) p[j]-=z.source[j];
    const double r=std::hypot(p[0],p[1],p[2]);
    if(!std::isfinite(r) || r<1.e-8) return false;
    eq.h={};
    for(int j=0;j<c.dims;j++) eq.h[j]=p[j]/r;
    eq.residual=z.value-r;
    if(z.satellite) {
        const auto index=c.clocks.find(z.system);
        if(index==std::string::npos) return false;
        const int j=c.dims+int(index);
        eq.h[j]=1.;
        eq.residual-=x[j];
    }
    return std::isfinite(eq.residual);
}

// Weighted Householder QR. We do not square the condition number when solving.
// Each diagonal is tested against the largest whitened input column norm.
inline bool solve(const Configuration& c,const Observations& measurements,const Vector& x,
                  Vector& step,Matrix& covariance) {
    int n=c.size(), m=int(measurements.size());
    if(m<n) return false;
    std::vector<Vector> a(m);
    std::vector<double> v(m);
    double norm=0;
    for(int i=0;i<m;i++) {
        const auto& z=measurements[i];
        Equation eq;
        if(!equation(c,x,z,eq)) return false;
        for(int j=0;j<n;j++) a[i][j]=eq.h[j]/z.sd;
        a[i][n]=eq.residual/z.sd;
    }
    for(int j=0;j<n;j++) {
        double s=0;
        for(int i=0;i<m;i++) s+=a[i][j]*a[i][j];
        norm=std::max(norm,std::sqrt(s));
    }
    if(!(norm>0) || !std::isfinite(norm)) return false;
    for(int j=0;j<n;j++) {
        double length=0;
        for(int i=j;i<m;i++) {
            v[i]=a[i][j];
            length=std::hypot(length,v[i]);
        }
        if(!(length>norm*1.e-9)) return false;
        const double r=-std::copysign(length,v[j]);
        v[j]-=r;
        const double beta=1./(length*length-a[j][j]*r);
        for(int col=j;col<=n;col++) {
            double alpha=0;
            for(int i=j;i<m;i++) alpha+=a[i][col]*v[i];
            for(int i=j;i<m;i++) a[i][col]-=beta*alpha*v[i];
        }
        a[j][j]=r;
    }
    Matrix inv{};
    for(int i=n-1;i>=0;i--) {
        double val=a[i][n];
        for(int j=i+1;j<n;j++) val-=a[i][j]*step[j];
        step[i]=val/a[i][i];
        if(!std::isfinite(step[i])) return false;
        for(int k=i;k<n;k++) {
            double y=(i==k?1.:0.);
            for(int j=i+1;j<=k;j++) y-=a[i][j]*inv[j][k];
            inv[i][k]=y/a[i][i];
        }
    }
    covariance={};
    for(int i=0;i<n;i++) for(int j=0;j<n;j++)
        covariance[i][j]=dot(inv[i],inv[j],n);
    return true;
}

inline double cost(const Configuration& c,const Observations& z,const Vector& x) {
    double sum=0;
    for(const auto& row:z) {
        Equation eq;
        if(!equation(c,x,row,eq)) return std::numeric_limits<double>::infinity();
        double a=eq.residual/row.sd;
        sum+=a*a;
    }
    return sum;
}

inline Estimate fit(const Configuration& c,const Observations& z,const Point& seed) {
    Estimate estimate;
    auto& x=estimate.state;
    const int n=c.size();
    for(int i=0;i<c.dims;i++) x[i]=seed[i];
    if(int(z.size())<n) {estimate.status="insufficient";return estimate;}
    estimate.status="iteration_limit";
    for(int iter=1;iter<=40;iter++) {
        Vector step{};
        estimate.iterations=iter;
        if(!solve(c,z,x,step,estimate.covariance)) {estimate.status="geometry";break;}
        double size=std::sqrt(dot(step,step,n));
        if(size<1.e-5) {estimate.status="ok";break;}
        if(size>1.e9) {estimate.status="divergent";break;}
        double original=cost(c,z,x);
        bool accepted=false;
        for(double scale=1.;scale>=1./4096.;scale*=.5) {
            Vector next=x;
            for(int j=0;j<n;j++) next[j]+=scale*step[j];
            if(cost(c,z,next)<=original+1.e-11*std::max(1.,original)) {
                x=next;
                accepted=true;
                break;
            }
        }
        if(!accepted) {
            estimate.status=size<.0005?"ok":"no_descent";
            break;
        }
    }
    return estimate;
}

inline Matrix sandwich(const Matrix& a,const Matrix& p,int n) {
    Matrix t{},result{};
    for(int i=0;i<n;i++) for(int k=0;k<n;k++) for(int j=0;j<n;j++) t[i][j]+=a[i][k]*p[k][j];
    for(int i=0;i<n;i++) for(int j=0;j<n;j++) result[i][j]=dot(t[i],a[j],n);
    return result;
}
inline Matrix identity(int n) {
    Matrix a{};
    for(int i=0;i<n;i++) a[i][i]=1.;
    return a;
}

class Filter {
    Configuration c;
    Estimate e;
    bool initialized=false;
    double sinceUpdate=0;
    void predict(double dt) {
        const int n=c.size();
        Matrix f=identity(2*n);
        for(int j=0;j<n;j++) {
            f[j][j+n]=dt;
            e.state[j]+=dt*e.state[j+n];
        }
        auto& p=e.covariance;
        p=sandwich(f,p,2*n);
        // Continuous white acceleration. Spectral densities are supplied
        // separately for the platform axes and receiver clock in metres.
        for(int j=0;j<n;j++) {
            double sd=j>=c.dims?c.clockAcceleration:c.acceleration;
            double q=sd*sd*dt;
            p[j][j]+=q*dt*dt/3.;
            p[j+n][j+n]+=q;
            p[j][j+n]+=q*dt*.5;
            p[j+n][j]+=q*dt*.5;
        }
    }
    // A previously unseen system adds a completely unknown bias. Initialise
    // it from its first row without moving the platform. The derivative of
    // bias = observed - distance is minus the line-of-sight Jacobian. Keep
    // all correlations and do not use the initialising row a second time.
    bool introduce(const Observation& row) {
        const int old=c.size(), n=old+1;
        if(n>6) return false;
        const auto prev=e;
        c.clocks.push_back(row.system);
        auto remap=[&](int k){return k<old?k:k+1;};
        e.state={};
        e.covariance={};
        auto& p=e.covariance;
        for(int j=0;j<2*old;j++) {
            e.state[remap(j)]=prev.state[j];
            for(int k=0;k<2*old;k++) p[remap(j)][remap(k)]=prev.covariance[j][k];
        }
        Equation eq;
        if(!equation(c,e.state,row,eq)) return false;
        e.state[old]=eq.residual;
        eq.h[old]=0.;
        Vector cross{};
        for(int j=0;j<2*n;j++) cross[j]=-dot(p[j],eq.h,2*n);
        for(int j=0;j<2*n;j++) p[old][j]=p[j][old]=cross[j];
        p[old][old]=row.sd*row.sd-dot(cross,eq.h,2*n);
        p[n+old][n+old]=c.driftSd*c.driftSd;
        return std::isfinite(p[old][old]) && p[old][old]>0.;
    }
    bool update(const Observations& z) {
        Observations remaining;
        for(const auto& row:z) {
            if(row.satellite && c.clocks.find(row.system)==std::string::npos) {
                if(!introduce(row)) return false;
            } else remaining.push_back(row);
        }
        const int n=2*c.size();
        const auto prior=e.state;
        auto& p=e.covariance;
        for(const auto& row:remaining) {
            Equation eq;
            if(!equation(c,prior,row,eq)) return false;
            auto& h=eq.h;
            double innovation=eq.residual;
            for(int j=0;j<n;j++) innovation-=h[j]*(e.state[j]-prior[j]);
            Vector k{};
            for(int i=0;i<n;i++) k[i]=dot(p[i],h,n);
            const double r=row.sd*row.sd;
            const double s=r+dot(h,k,n);
            if(!std::isfinite(s) || s<=0) return false;
            Matrix correction=identity(n);
            for(int i=0;i<n;i++) {
                k[i]/=s;
                e.state[i]+=k[i]*innovation;
                for(int j=0;j<n;j++) correction[i][j]-=k[i]*h[j];
            }
            // Joseph covariance update, same linearization for the entire epoch.
            p=sandwich(correction,p,n);
            for(int i=0;i<n;i++) for(int j=i;j<n;j++) {
                const double v=(p[i][j]+p[j][i])*.5+k[i]*k[j]*r;
                p[i][j]=p[j][i]=v;
                if(!std::isfinite(v) || (i==j && v<0)) return false;
            }
        }
        for(int i=0;i<n;i++) if(!std::isfinite(e.state[i])) return false;
        return true;
    }
public:
    explicit Filter(Configuration conf):c(conf) {}
    const Configuration& config() const {return c;}
    Estimate step(const Configuration& active,const Observations& measurements,
                  const Estimate& wls,double dt,bool reset) {
        sinceUpdate+=dt;
        if(reset || dt>c.resetSeconds || sinceUpdate>c.resetSeconds) initialized=false;
        if(!initialized) {
            c=active;
            if(!wls.valid()) return wls;
            e=wls;
            const int n=c.size();
            for(int i=0;i<n;i++) {
                double sd=i>=c.dims?c.driftSd:c.velocitySd;
                e.covariance[i+n][i+n]=sd*sd;
            }
            initialized=true;
            e.status="initialized";
            e.iterations=0;
            sinceUpdate=0;
            return e; // Never feed the same observations to the filter twice.
        }
        predict(dt);
        if(measurements.empty()) {
            e.status="prediction_only";
        } else if(!update(measurements)) {
            initialized=false;
            e.status="filter_error";
        } else {
            e.status="updated";
            sinceUpdate=0;
        }
        return e;
    }
};
} // namespace navigation
