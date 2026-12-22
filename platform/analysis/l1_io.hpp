#pragma once
#include <QtCore/QJsonObject>
#include <QtCore/QJsonDocument>
#include <QtCore/QJsonArray>
#include <QtCore/QStringList>
#include <QtCore/QSet>
#include <QtCore/QMap>
#include <cstdio>
#include <cstdlib>
#include <cstdarg>
#include <cstring>
#include <cstdint>
#include <algorithm>
#include <memory>
#include <vector>
#include <cmath>
#include <stdexcept>
#include <iostream>
#ifdef _WIN32
#include <io.h>
#include <fcntl.h>
#endif
#include "pocket_sdr.h"

namespace wide {
using Object=QJsonObject;
using Array=QJsonArray;
using Count=qint64;
inline void require(bool valid,const char *reason) {
    if(!valid) throw std::invalid_argument(reason);
}
inline void writeLine(const Object& obj) {
    auto data=QJsonDocument(obj).toJson(QJsonDocument::Compact);
    data.append('\n');
    if(std::fwrite(data.constData(),1,size_t(data.size()),stdout)!=size_t(data.size()))
        throw std::runtime_error("cannot write L1 results");
}
inline void drain() {
    if(std::fflush(stdout)) throw std::runtime_error("cannot flush L1 results");
}
inline int satellite(const QString& sat) {
    bool valid=false;
    const int index=sat.mid(1).toInt(&valid);
    require(valid && index>=1 && sat.size()==3 && sat.mid(1)==QString("%1").arg(index,2,10,QChar('0')) &&
            ((sat[0]=='G' && index<=32)||(sat[0]=='E' && index<=36)),"invalid satellite identifier");
    return index;
}
struct Arguments {
    QMap<QString,QString> values;
    Arguments(int argc,char **argv) {
        require(argc%2==0,"expected option value pairs");
        for(int i=2;i<argc;i+=2) {
            const QString key=QString::fromLatin1(argv[i]);
            require(key.startsWith("--") && !values.contains(key) && *argv[i+1],"duplicate or invalid option");
            values.insert(key,QString::fromLatin1(argv[i+1]));
        }
    }
    QString get(const QString& key, const QString& def={}) {
        return values.contains(key)?values.take(key):def;
    }
    Count integer(const QString& key,Count fallback,Count low,Count high) {
        bool ok=true;
        const auto value=values.contains(key)?values.take(key).toLongLong(&ok):fallback;
        if(!ok || value<low || value>high) throw std::invalid_argument(("invalid "+key).toStdString());
        return value;
    }
    double decimal(const QString& key,double fallback,double low,double high) {
        bool ok=true;
        const auto value=values.contains(key)?values.take(key).toDouble(&ok):fallback;
        if(!ok || !std::isfinite(value) || value<low || value>high)
            throw std::invalid_argument(("invalid "+key).toStdString());
        return value;
    }
    void done() const {require(values.isEmpty(),"unrecognized option");}
};
}
