#pragma once
#include "desk_widgets.hpp"
#include <QJsonArray>
#include <algorithm>
#include <QJsonDocument>

namespace toa::desktop {
class TrialList final: public QAbstractTableModel {
    struct Entry {Object data;QStringList cells;QString search;};
    QList<Entry> rows;
    QList<int> shown;
    const QStringList headers={"记录时间","项目 · 测点","模板","来源","状态","本机记录","计划 s","距离 m","提示"};
    static QString describe(const QJsonArray& reasons) {
        static const QMap<QString,QString> messages={
            {"not_completed","未完成"},{"release_unconfirmed","无释放确认"},{"invalid_plan","计划异常"},
            {"missing_capture","缺结束记录"},{"invalid_capture","采集摘要异常"},{"missing_pair","缺双端结果"},
            {"invalid_pair","双端记录异常"},{"missing_base","本机缺基站"},{"missing_terminal","本机缺终端"},
            {"ambiguous_base","基站有多份"},{"ambiguous_terminal","终端有多份"},{"conflict_base","基站信息冲突"},
            {"conflict_terminal","终端信息冲突"},{"site_conflict","测点冲突"},{"duplicate_pair","双端编号重复"},
            {"duplicate_run","试次重复"},{"conflict_pair","与双端信息冲突"},{"unmatched_pair","未唯一关联"},
            {"ambiguous_link","时标记录有多份"},{"missing_gnss","缺卫星记录"},{"ambiguous_gnss","卫星有多份"},
            {"conflict_link","关联冲突"},{"check_timing","授时待查"},{"incomplete_rx","未收全"},{"gap_or_unknown","间断或未知"},{"clipping","有削顶"},{"missing_ack","缺发送确认"}};
        QStringList parts;
        for(const auto& reason:reasons) parts<<messages.value(reason.toString(),reason.toString());
        return parts.isEmpty()?"—":parts.join("、");
    }
    static QString source(const Object& r) {
        return !r.contains("physical")?"未知":r["physical"].toBool()?"实机":r["source"]=="file"?"回放":"模拟";
    }
    static QString status(const Object& r) {
        const auto s=r["state"].toString();
        return s=="completed"?"完成":s=="stopped"?"已停止":s=="failed"?"失败":"待核对";
    }
    static QString number(const QJsonValue& x) {return x.isDouble()?engineering(x.toDouble(),6):"—";}
    static QString parts(const Object& r) {
        QStringList found;
        if(r["kind"]=="pair") found<<"双端";
        auto a=endpoint(r,"base"),b=endpoint(r,"terminal");
        if(!a.isEmpty()) found<<"基站";
        if(!b.isEmpty()) found<<(r["profile"].toString().startsWith("gnss")?"卫星":"终端");
        if(r.contains("gnss_folder")) found<<"GNSS";
        return found.isEmpty()?"单端":found.join(" · ");
    }
public:
    static Object endpoint(const Object& r,QString role) {
        if(r["kind"]=="run") return r["role"]==role?r:Object{};
        auto a=r[role].toObject();
        return a.contains("folder")?a:Object{};
    }
    explicit TrialList(QObject* owner):QAbstractTableModel(owner) {}
    int rowCount(const QModelIndex& parent={}) const override {return parent.isValid()?0:int(shown.size());}
    int columnCount(const QModelIndex& parent={}) const override {return parent.isValid()?0:int(headers.size());}
    QVariant headerData(int i,Qt::Orientation o,int role) const override {
        return o==Qt::Horizontal && role==Qt::DisplayRole?QVariant(headers.at(i)):QVariant();
    }
    QVariant data(const QModelIndex& i,int role) const override {
        if(!i.isValid() || i.row()>=shown.size()) return {};
        const auto& r=rows.at(shown.at(i.row()));
        if(role==Qt::DisplayRole) return r.cells.at(i.column());
        if(role==Qt::ToolTipRole) return Qt::convertFromPlainText(r.cells.at(i.column()));
        if(role==Qt::ForegroundRole && (i.column()==8 || i.column()==4) && !r.data["flags"].toArray().isEmpty())
            return QBrush(QColor("#99401e"));
        return {};
    }
    Object record(int i) const {return i>=0 && i<shown.size()?rows.at(shown.at(i)).data:Object{};}
    void replace(const QList<Object>& all) {
        beginResetModel();
        rows.clear();shown.clear();
        for(const auto& r:all) {
            auto dt=QDateTime::fromString(r["utc"].toString(),Qt::ISODateWithMs);
            QStringList site;
            for(auto k:{"project","point"}) if(!r[k].toString().isEmpty()) site<<r[k].toString();
            const QString stamp=dt.isValid()?dt.toLocalTime().toString("yyyy-MM-dd HH:mm:ss"):"—";
            QStringList cells{stamp,site.isEmpty()?"—":site.join(" · "),r["profile"].toString("—").toUpper(),
                source(r),status(r),parts(r),number(r["duration_s"]),number(r["distance_m"]),describe(r["flags"].toArray())};
            auto text=cells.join(' ')+" "+r["link_id"].toString()+" "+r["run_id"].toString();
            for(auto k:{"terminal","base"}) text+=" "+r[k].toObject().value("run_id").toString();
            rows.append({r,cells,text+" "+r["gnss_run_id"].toString()});
        }
        endResetModel();
    }
    void selectRows(const QString& phrase,const QString& flags,const QString& kind) {
        auto terms=phrase.simplified().split(' ',Qt::SkipEmptyParts);
        beginResetModel();
        shown.clear();
        for(int i=0;i<rows.size();++i) {
            const auto& e=rows.at(i);
            const auto& r=e.data;
            if(!kind.isEmpty() && !r["profile"].toString().startsWith(kind)) continue;
            const auto a=r["flags"].toArray();
            if(flags=="check" && a.isEmpty()) continue;
            if(flags=="joint" && !r.contains("gnss_folder")) continue;
            if(flags=="physical" && !r["physical"].toBool()) continue;
            if(flags=="virtual" && (!r.contains("physical") || r["physical"].toBool())) continue;
            if(flags=="failed" && r["state"]=="completed") continue;
            if(flags=="missing" && !a.contains("missing_base") && !a.contains("missing_terminal")) continue;
            if(flags=="gap" && !a.contains("incomplete_rx") && !a.contains("gap_or_unknown")) continue;
            if(!std::all_of(terms.begin(),terms.end(),[&](QString x){return e.search.contains(x,Qt::CaseInsensitive);})) continue;
            shown.append(i);
        }
        endResetModel();
    }
};

class CatalogPanel final: public QWidget {
    QLineEdit *path=line({},"选择实验根目录、项目或已复制的试次目录"),
              *query=line({},"项目、测点、日期、状态或编号");
    QComboBox *scope=select({{"全部记录",""},{"含联合记录","joint"},{"需核对","check"},{"未完成","failed"},{"缺本机记录","missing"},
                              {"接收不完整","gap"},{"实机","physical"},{"模拟或回放","virtual"}}),
              *kind=select({{"全部信号",""},{"SSB","ssb"},{"PRS","prs"},{"SRS","srs"},{"GNSS","gnss"}});
    QPushButton *go=button("扫描目录","primary"),*pick=button("浏览"),*use=button("用采集路径"),*cancel=button("取消"),
        *base=button("校验基站"),*terminal=button("校验终端"),*copy=button("填入交接"),*open=button("打开目录");
    QLabel *summary=label("尚未扫描","state"),*detail=label("选择一条记录查看各端采集情况","sub");
    QPlainTextEdit *info=new QPlainTextEdit;
    QTableView *table=new QTableView;
    TrialList *model=new TrialList(this);
    QProcess proc;
    bool active=false,idle=true,aborted=false,bad=false;
    QByteArray pending;
    QList<Object> rows;
    Object totals;
    Object current() const {return model->record(table->currentIndex().row());}
    static QString numText(const Object& o,const QString& key) {
        auto x=o.value(key);
        return x.isDouble()?engineering(x.toDouble(),6):x.toString("—");
    }
    void refreshSelection() {
        const auto row=current();
        const auto b=TrialList::endpoint(row,"base"),t=TrialList::endpoint(row,"terminal");
        const bool ok=idle && !active && !row.isEmpty();
        base->setEnabled(ok && b.contains("capture_sha256"));
        terminal->setEnabled(ok && t.contains("capture_sha256"));
        terminal->setText(row["profile"].toString().startsWith("gnss")?"校验 GNSS":"校验终端");
        open->setEnabled(ok);
        copy->setEnabled(ok && (row["kind"]=="pair"?row.contains("link_id"):row.contains("capture_sha256")));
        if(row.isEmpty()) {
            detail->setText("选择记录查看两端情况");
            info->clear();return;
        }
        detail->setText((row["kind"]=="pair"?QString("双端编号  "):QString("单端编号  "))+
            row.value(row["kind"]=="pair"?"link_id":"run_id").toString("未知"));
        QStringList lines;
        if(row["kind"]=="pair") lines<<"双端记录    "+QDir::toNativeSeparators(row["folder"].toString());
        for(const auto& r:{b,t}) {
            if(r.isEmpty()) continue;
            const bool rx=r["direction"]=="rx";
            QString role=r["role"]=="base"?"基站":r["profile"].toString().startsWith("gnss")?"卫星":"终端";
            auto gain="增益 "+numText(r,"gain_db")+" → "+numText(r,"final_gain_db")+" dB";
            auto counts=rx?"样本 "+numText(r,"samples")+"  ·  已知丢样 "+numText(r,"known_lost_samples")+
                          "  ·  未知缺口 "+numText(r,"unknown_gap_count"):
                        "确认 / 已提交 "+numText(r,"acknowledged_bursts")+" / "+numText(r,"accepted_bursts");
            lines<<role+(rx?" RX":" TX")+"    "+gain+"  ·  "+counts+"  ·  标记 "+numText(r,"marker_count")
                <<"    "+QDir::toNativeSeparators(r["folder"].toString());
        }
        if(row.contains("time_link")) {
            lines<<"同场 GNSS 候选    "+QDir::toNativeSeparators(row["gnss_folder"].toString())
                 <<"时间记录    "+QDir::toNativeSeparators(row["time_link"].toString())+"    ·    重叠范围待核验";
        }
        if(lines.isEmpty()) lines<<QDir::toNativeSeparators(row["folder"].toString());
        info->setPlainText(lines.join('\n'));
    }
    void filter() {
        model->selectRows(query->text(),value(scope),value(kind));
        if(model->rowCount()) table->selectRow(0);
        refreshSelection();
        if(!totals.isEmpty()) {
            int skipped=totals.value("skipped_directories").toInt(),flagged=totals.value("flagged").toInt();
            auto s=QString("显示 %1 / %2 条    ·    共 %3 条待核对").arg(model->rowCount()).arg(rows.size()).arg(flagged);
            if(skipped) s+=QString("    ·    跳过目录 %1").arg(skipped);
            auto unreadable=totals.value("unreadable_links").toInt();
            if(unreadable) s+=QString("   ·   %1 份时标文件异常").arg(unreadable);
            tone(summary,s,(skipped || flagged || unreadable)?"warn":"ok");
        }
    }
    void clear() {
        totals={};rows.clear();pending.clear();model->replace({});filter();tone(summary,"尚未扫描");
    }
    void consume() {
        pending+=proc.readAllStandardOutput();
        qsizetype start=0,end=0;
        while((end=pending.indexOf('\n',start))>=0) {
            auto doc=QJsonDocument::fromJson(pending.mid(start,end-start)).object();
            start=end+1;
            if(!totals.isEmpty() || !doc.value("metadata_only").toBool()) bad=true;
            else if(doc.value("type")=="trial") rows.append(doc);
            else if(doc.value("type")=="catalog") totals=doc;
            else bad=true;
        }
        pending.remove(0,start);
        if(active && totals.isEmpty() && !rows.isEmpty()) tone(summary,QString("读取中 · %1 条").arg(rows.size()));
    }
    void finish(bool ok) {
        if(!active) return;
        consume();
        active=false;
        const bool done=ok && !bad && !aborted && pending.trimmed().isEmpty() &&
              totals.value("schema")=="toa-trial-catalog/v1" && totals.value("rows").toInteger(-1)==rows.size();
        if(done) {
            model->replace(rows);filter();
        } else {
            clear();
            tone(summary,aborted?"已取消":"请检查目录或元数据读取权限","warn");
        }
        if(refreshState) refreshState();
        if(ready) ready(done);
    }
    void scan() {
        if(active || !idle) return;
        clear();
        try {
            const auto dir=QDir::fromNativeSeparators(path->text().trimmed());
            require(!dir.isEmpty() && !dir.startsWith("//") && QDir::isAbsolutePath(dir),"请选择本机目录");
            const auto exe=executable("toa-capture");
            active=true;aborted=false;bad=false;
            tone(summary,"正在读取元数据");
            if(refreshState) refreshState();
            proc.start(exe,{"catalog",dir},QIODevice::ReadOnly);
        } catch(const std::exception& e) {
            tone(summary,QString::fromUtf8(e.what()),"warn");
            if(ready) ready(false);
        }
    }
public:
    std::function<void()> refreshState;
    std::function<QString()> dataRoot;
    std::function<void(const QString&)> verify;
    std::function<void(const Object&)> deliver;
    std::function<void(bool)> ready;
    bool busy() const {return active;}
    void stop() {if(active) {aborted=true;proc.kill();}}
    void enable(bool allowed) {
        idle=allowed;
        for(auto b:{pick,use,go}) b->setEnabled(allowed && !active);
        path->setEnabled(allowed && !active);cancel->setEnabled(active);
        table->setEnabled(!active);
        refreshSelection();
    }
    explicit CatalogPanel(QWidget* owner=nullptr):QWidget(owner) {
        auto body=boxLayout(this,true,0,11);
        auto top=frame();
        auto box=boxLayout(top,true,15,9);
        auto title=row();
        title->addWidget(label("本地试次台账","title"));
        title->addWidget(label("仅读取元数据。按本机时间显示，双端取结束时间，单端取建档时间。","muted"));
        title->addStretch();title->addWidget(summary);
        box->addLayout(title);
        auto dirs=row();
        dirs->addWidget(path,1);
        for(auto b:{pick,use,go,cancel}) dirs->addWidget(b);
        box->addLayout(dirs);
        auto line1=row();
        line1->addWidget(query,1);query->setClearButtonEnabled(true);
        line1->addWidget(kind);line1->addWidget(scope);
        line1->addWidget(label("自动关联要求编号唯一。填入后仍需校验文件。","muted"));
        box->addLayout(line1);body->addWidget(top);
        table->setModel(model);
        table->setEditTriggers(QAbstractItemView::NoEditTriggers);
        table->setSelectionBehavior(QAbstractItemView::SelectRows);
        table->setSelectionMode(QAbstractItemView::SingleSelection);
        table->setAlternatingRowColors(true);table->setShowGrid(false);
        table->setMinimumHeight(224);
        table->verticalHeader()->hide();table->verticalHeader()->setDefaultSectionSize(34);
        table->horizontalHeader()->setStretchLastSection(true);
        table->horizontalHeader()->setDefaultAlignment(Qt::AlignLeft|Qt::AlignVCenter);
        table->setStyleSheet("QTableView{background:white;alternate-background-color:#f6fafc;border:1px solid #d5e1e8;"
            "selection-color:#12384a;selection-background-color:#d6eeec}QHeaderView::section{background:#e1ebf0;"
            "padding:6px 4px;color:#335568;border:none;font-weight:600}");
        int c=0;
        for(int w:{174,181,88,62,70,144,70,74,150}) table->setColumnWidth(c++,w);
        body->addWidget(table,1);
        auto panel=frame();
        auto details=boxLayout(panel,true,13,8);
        auto actions=row();actions->addWidget(detail,1);
        for(auto b:{open,base,terminal,copy}) actions->addWidget(b);
        details->addLayout(actions);
        info->setReadOnly(true);info->setLineWrapMode(QPlainTextEdit::NoWrap);
        info->setFixedHeight(128);
        details->addWidget(info);body->addWidget(panel);
        connect(table->selectionModel(),&QItemSelectionModel::currentRowChanged,this,[this]{refreshSelection();});
        connect(path,&QLineEdit::textChanged,this,[this]{clear();});
        connect(query,&QLineEdit::textChanged,this,[this]{filter();});
        for(auto b:{scope,kind}) connect(b,&QComboBox::currentIndexChanged,this,[this]{filter();});
        connect(go,&QPushButton::clicked,this,[this]{scan();});
        connect(use,&QPushButton::clicked,this,[this]{if(dataRoot) path->setText(dataRoot());});
        connect(pick,&QPushButton::clicked,this,[this]{
            auto p=QFileDialog::getExistingDirectory(this,"选择本机试次目录",path->text());
            if(!p.isEmpty()) path->setText(QDir::toNativeSeparators(p));
        });
        connect(cancel,&QPushButton::clicked,this,[this]{stop();});
        connect(open,&QPushButton::clicked,this,[this]{launchFolder(current()["folder"].toString());});
        for(auto b:{base,terminal}) connect(b,&QPushButton::clicked,this,[this,b]{
            if(verify) verify(TrialList::endpoint(current(),b==base?"base":"terminal").value("folder").toString());
        });
        connect(copy,&QPushButton::clicked,this,[this]{if(deliver) deliver(current());});
        connect(&proc,&QProcess::readyReadStandardOutput,this,[this]{consume();});
        connect(&proc,&QProcess::finished,this,[this](int c,QProcess::ExitStatus s){finish(c==0 && s==QProcess::NormalExit);});
        connect(&proc,&QProcess::errorOccurred,this,[this](QProcess::ProcessError e){
            if(e==QProcess::FailedToStart) finish(false);
        });
        enable(true);
    }
    void browse(const QString& dir) {
        path->setText(QDir::toNativeSeparators(QFileInfo(dir).absoluteFilePath()));
        scan();
    }
    void checkOffline(const QString& link) {
        require(!active && totals.value("runs").toInt()==6 && totals.value("paired_runs").toInt()==2 &&
                model->rowCount()==5,"catalog did not resolve offline records");
        choose(scope,"joint");
        require(model->rowCount()==4 && totals.value("joint_candidates").toInt()==4,"joint trial lookup");
        choose(scope,"");
        choose(kind,"gnss");
        require(model->rowCount()==1,"GNSS selection");
        choose(kind,"srs");query->setText(link);
        require(model->rowCount()==1 && current()["kind"]=="pair" && base->isEnabled() &&
                terminal->isEnabled() && copy->isEnabled(),"catalog pair lookup");
        require(current().contains("time_link") && current().contains("gnss_folder"),"missing linked GNSS");
        copy->click();
        query->clear();choose(kind,"");
    }
};
} // namespace toa::desktop
