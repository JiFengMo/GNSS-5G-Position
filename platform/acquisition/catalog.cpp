#include "catalog.hpp"
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QMap>
#include <QRegularExpression>
#include <QSet>
#include <algorithm>

namespace toa {
namespace {
bool id(const QString& s) {
    static const QRegularExpression pattern("^[0-9a-f]{32}$");
    return pattern.match(s).hasMatch();
}
bool indirect(const QFileInfo& f) {
    return f.isSymLink() || f.isJunction();
}
bool mark(const QString& dir,const QString& name) {
    const QFileInfo file(dir+"/"+name);
    return indirect(file) || file.isFile();
}
Object metadata(const QString& dir,const QString& name,QString* hash=nullptr) {
    const QFileInfo file(dir+"/"+name);
    require(!indirect(file) && file.isFile(),"piece_missing_or_link");
    QFile input(file.absoluteFilePath());
    constexpr qint64 limit=64LL<<20;
    require(input.open(QIODevice::ReadOnly) && input.size()>0 && input.size()<=limit,"piece_unreadable");
    auto bytes=input.read(limit+1);
    require(bytes.size()<=limit && input.atEnd() && bytes.size()==input.size(),"piece_changed");
    auto obj=json(bytes);
    if(hash) *hash=sha256(bytes);
    return obj;
}
void fields(Object& dest,const Object& src,std::initializer_list<const char*> names) {
    for(auto k:names) {
        const auto v=src.value(k);
        if(!v.isArray() && !v.isObject() && (!v.isString() || v.toString().size()<=4096))
            dest.insert(k,v);
    }
}
void flag(Object& r,const QString& reason) {
    auto a=r.value("flags").toArray();
    if(!a.contains(reason)) a.append(reason);
    r["flags"]=a;
}
Object item(const QString& kind,const QString& dir) {
    return Object{{"type","trial"},{"kind",kind},{"folder",dir},{"flags",QJsonArray{}},
                  {"state","missing"},{"metadata_only",true}};
}
void outcome(Object& r) {
    if(r.value("state")!="completed") flag(r,"not_completed");
    if(!r.value("released").toBool()) flag(r,"release_unconfirmed");
}
Object run(const QString& dir) {
    Object r=item("run",dir);
    try {
        const auto p=metadata(dir,"plan.json");
        auto tag=p.value("template").toObject().value("id").toString();
        require(p.value("schema")=="toa-lab-plan/v1" && !tag.isEmpty() && tag.size()<=100 &&
                id(p.value("run_id").toString()) && id(p.value("link_id").toString()) &&
                (p.value("role")=="terminal" || p.value("role")=="base") &&
                (p.value("direction")=="rx" || p.value("direction")=="tx") &&
                p.value("physical").isBool() && p.value("source").isString(),"bad plan");
        fields(r,p,{"run_id","link_id","direction","role","project","point","distance_m","utc","source",
                    "duration_s","physical","clock_mode","template_sha256","gain_db","gain_mode"});
        r["profile"]=tag;
        r["master_hz"]=p.value("template").toObject().value("master_clock_hz");
    } catch(const std::exception&) {
        flag(r,"invalid_plan");
        return r;
    }
    if(!mark(dir,"capture.json")) {
        flag(r,"missing_capture");
        return r;
    }
    try {
        QString hash;
        const auto c=metadata(dir,"capture.json",&hash);
        require(c.value("schema")=="toa-lab-capture/v1" && c.value("state").isString(),"bad capture");
        for(auto k:{"run_id","link_id","direction","source"})
            require(c.value(k)==r.value(k),"capture identity");
        r["capture_sha256"]=hash;
        fields(r,c,{"state","closed_utc","released","samples","segments","known_lost_samples","unknown_gap_count",
                    "host_discarded_samples","driver_discontinuities","full_coverage","continuous","gain_changes",
                    "final_gain_db","accepted_bursts","acknowledged_bursts","signal_events","marker_count"});
        outcome(r);
        if(r.value("direction")=="rx") {
            if(!r.value("full_coverage").toBool()) flag(r,"incomplete_rx");
            if(!c.value("continuous").toBool() || c.value("known_lost_samples").toString()!="0" ||
               c.value("unknown_gap_count").toInteger(-1)!=0 || c.value("driver_discontinuities").toInteger()>0 ||
               c.value("host_discarded_samples").toString("0")!="0") flag(r,"gap_or_unknown");
            if(c.value("levels").toObject().value("clipped_components").toVariant().toLongLong()>0)
                flag(r,"clipping");
        } else if(c.value("accepted_bursts").toInteger(-1)<=0 ||
                  c.value("acknowledged_bursts")!=c.value("accepted_bursts")) flag(r,"missing_ack");
    } catch(const std::exception&) {flag(r,"invalid_capture");}
    return r;
}
Object controller(const QString& dir) {
    Object r=item("pair",dir);
    if(!mark(dir,"pair.json")) {
        flag(r,"missing_pair");
        return r;
    }
    try {
        const auto p=metadata(dir,"pair.json");
        require(p.value("schema")=="toa-lab-pair-result/v1" && id(p.value("link_id").toString()) &&
                p.value("physical").isBool() && p.value("profile").isString() &&
                p.value("state").isString(),"bad pair");
        fields(r,p,{"link_id","profile","clock_mode","physical","template_sha256","duration_s","utc",
                    "state","released","tx_role","rx_role"});
        for(auto k:{"base","terminal"}) {
            Object peer;
            fields(peer,p.value(k).toObject(),{"direction","released","run_id","role","state","source","capture_sha256"});
            r[k]=peer;
        }
        outcome(r);
    } catch(const std::exception&) {flag(r,"invalid_pair");}
    return r;
}
bool matches(const Object& pair,const Object& peer,const Object& local,const QString& role) {
    if(local.value("role")!=role || peer.value("role")!=role) return false;
    for(auto key:{"link_id","profile","physical","template_sha256","clock_mode"})
        if(pair.value(key)!=local.value(key)) return false;
    for(auto key:{"direction","source","run_id"}) if(peer.value(key)!=local.value(key)) return false;
    const auto hash=peer.value("capture_sha256");
    if(!hash.isUndefined() && !hash.isNull() && hash!=local.value("capture_sha256")) return false;
    if(local.contains("capture_sha256") &&
       (peer.value("state")!=local.value("state") || peer.value("released")!=local.value("released"))) return false;
    return true;
}
} // namespace

void listTrials(const QString& path,const Publish& publish) {
    const auto normalized=QDir::fromNativeSeparators(path);
    require(!normalized.isEmpty() && !normalized.startsWith("//"),"choose a local trial folder");
    const QFileInfo top(normalized);
    require(!indirect(top) && top.isDir() && top.isReadable() && !QDir(top.absoluteFilePath()).isRoot(),
            "choose a readable data directory, not a filesystem root or link");
    const auto root=top.canonicalFilePath();
    require(!root.isEmpty() && !root.startsWith("//"),"invalid data directory");
    QList<QString> todo{root};
    QList<Object> runs,pairs;
    QMap<QString,QList<int>> index;
    QMap<QString,int> uses,links;
    QMap<QString,QList<Object>> attachments;
    int scanned=0,skipped=0,badLinks=0;
    while(!todo.isEmpty()) {
        const auto dir=todo.takeLast();
        ++scanned;
        if(mark(dir,"time-link.json")) {
            try {
                auto t=metadata(dir,"time-link.json");
                auto cell=t.value("link_5g").toString();
                require(t.value("schema")=="toa-lab-association/v1" && id(cell) &&
                        id(t.value("link_gnss").toString()) && t.value("physical").isBool() &&
                        t.value("terminal_master_hz").toInteger()>0 && t.value("gnss_master_hz").toInteger()>0,
                        "bad association");
                Object brief{{"file",dir+"/time-link.json"}};
                fields(brief,t,{"link_gnss","terminal_master_hz","gnss_master_hz","physical","status"});
                attachments[cell].append(brief);
            } catch(const std::exception&) {++badLinks;}
        }
        bool single=mark(dir,"plan.json") || mark(dir,"capture.json");
        bool pair=mark(dir,"pair.json") || mark(dir,"pair-events.jsonl");
        if(single) {
            auto r=run(dir);
            if(r.contains("run_id")) index[r.value("run_id").toString()].append(int(runs.size()));
            runs.append(r);
        }
        if(pair) {
            auto p=controller(dir);
            if(p.contains("link_id")) ++links[p.value("link_id").toString()];
            for(auto k:{"base","terminal"}) {
                auto rid=p.value(k).toObject().value("run_id").toString();
                if(id(rid)) ++uses[rid];
            }
            pairs.append(p);
        }
        // A trial is a leaf. In particular, do not descend into copied
        // attachments under a trial or into historical output paths.
        if(single || pair) continue;
        const auto children=QDir(dir).entryInfoList(QDir::Dirs|QDir::Hidden|QDir::NoDotAndDotDot,QDir::Name);
        for(const auto& f:children) {
            if(indirect(f) || !f.isReadable()) {++skipped;continue;}
            todo.append(f.absoluteFilePath());
        }
    }

    QSet<int> used;
    for(auto& p:pairs) {
        if(!p.contains("link_id")) continue;
        if(links.value(p.value("link_id").toString())!=1) flag(p,"duplicate_pair");
        for(auto role:{"terminal","base"}) {
            const auto peer=p.value(role).toObject();
            const auto rid=peer.value("run_id").toString();
            const auto ids=index.value(rid);
            if(!id(rid) || ids.isEmpty()) {flag(p,"missing_"+QString(role));continue;}
            if(ids.size()!=1 || uses.value(rid)!=1 || p.value("flags").toArray().contains("duplicate_pair")) {
                flag(p,"ambiguous_"+QString(role));continue;
            }
            const int slot=ids.first();
            const auto& local=runs.at(slot);
            if(!matches(p,peer,local,role)) {
                flag(p,"conflict_"+QString(role));flag(runs[slot],"conflict_pair");continue;
            }
            used.insert(slot);
            p[role]=local;
            if(!p.contains("project")) fields(p,local,{"project","point","distance_m"});
            else for(auto k:{"project","point","distance_m"})
                if(p.value(k)!=local.value(k)) flag(p,"site_conflict");
            for(const auto& reason:local.value("flags").toArray()) flag(p,reason.toString());
        }
    }
    for(int i=0;i<runs.size();++i) if(!used.contains(i)) {
        auto& r=runs[i];
        const auto rid=r.value("run_id").toString();
        if(index.value(rid).size()>1) flag(r,"duplicate_run");
        if(uses.value(rid)>0) flag(r,"unmatched_pair");
        pairs.append(r);
    }
    // One continuous GNSS recording can be referenced by several local
    // terminal trials. The catalog finds candidates only. The timeline
    // verifier checks individual witnesses before accepting an overlap.
    QMap<QString,QList<int>> satellites;
    QMap<QString,int> cells;
    for(int i=0;i<pairs.size();++i) {
        const auto& row=pairs.at(i);
        if(!row.contains("link_id")) continue;
        const auto link=row.value("link_id").toString();
        if(row.value("profile").toString().startsWith("gnss-")) {
            if(row.value("role")=="terminal" && row.value("direction")=="rx") satellites[link].append(i);
        } else if(row.value("kind")=="pair" || row.value("role")=="terminal") ++cells[link];
    }
    int joint=0;
    for(auto& r:pairs) {
        const auto link=r.value("link_id").toString();
        if(!attachments.contains(link) || r.value("profile").toString().startsWith("gnss-")) continue;
        const auto terminal=r.value("kind")=="pair"?r.value("terminal").toObject():r;
        if(terminal.value("role")!="terminal" || !terminal.contains("folder")) continue;
        const auto candidates=attachments.value(link);
        if(candidates.size()!=1 || cells.value(link)!=1) {flag(r,"ambiguous_link");continue;}
        const auto& t=candidates.first();
        auto ids=satellites.value(t.value("link_gnss").toString());
        if(ids.size()!=1) {flag(r,ids.isEmpty()?"missing_gnss":"ambiguous_gnss");continue;}
        const auto& g=pairs.at(ids.first());
        if(t.value("physical")!=terminal.value("physical") || t.value("physical")!=g.value("physical") ||
           t.value("gnss_master_hz")!=g.value("master_hz") || t.value("terminal_master_hz")!=terminal.value("master_hz") ||
           !g.contains("capture_sha256") || !terminal.contains("capture_sha256")) {flag(r,"conflict_link");continue;}
        r["gnss_folder"]=g.value("folder");
        r["time_link"]=t.value("file");
        r["gnss_run_id"]=g.value("run_id");
        r["association_status"]=t.value("status");
        if(t.value("physical").toBool() && t.value("status")!="consistent") flag(r,"check_timing");
        ++joint;
    }
    std::sort(pairs.begin(),pairs.end(),[](const Object& a,const Object& b){
        if(a.value("utc")==b.value("utc")) return a.value("folder").toString()<b.value("folder").toString();
        return a.value("utc").toString()>b.value("utc").toString();
    });
    int flagged=0;
    for(const auto& row:pairs) {
        if(!row.value("flags").toArray().isEmpty()) ++flagged;
        publish(row);
    }
    publish({{"type","catalog"},{"schema","toa-trial-catalog/v1"},{"root",root},{"metadata_only",true},
             {"rows",qint64(pairs.size())},{"flagged",flagged},{"runs",qint64(runs.size())},
             {"joint_candidates",joint},{"unreadable_links",badLinks},{"paired_runs",qint64(used.size())},{"skipped_directories",skipped},{"scanned_directories",scanned}});
}
} // namespace toa
