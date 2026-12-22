"""Operate the hidden desktop on a fresh, synthetic SRS trial."""
from pathlib import Path
import sys
import tempfile
import time

from workbench import application, Studio, C
from test_measure import simulate


def main():
    app = application()
    binary = Path(sys.argv[1]).resolve(strict=True)
    ext = ".exe" if sys.platform=="win32" else ""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)/"内部软件测试"
        folder.mkdir()
        _, inputs = simulate(folder, binary/("toa-pair"+ext), binary/("toa-capture"+ext),"srs40")
        win = Studio(binary, folder/"private")
        win.setAttribute(C.Qt.WA_DontShowOnScreen)
        win.show()
        task = win.tasks
        app.processEvents()
        assert task.workers.value()==0 and not task.separate.isEnabled()
        task.flags["path_fit"].setChecked(True)
        assert task.separate.isEnabled()
        task.flags["path_fit"].setChecked(False)
        assert win.intake.workers.value()==0 and not win.intake.separate.isEnabled()
        win.intake.path.setChecked(True)
        assert win.intake.separate.isEnabled()
        win.intake.path.setChecked(False)
        for i, keys in enumerate((["pair","base","terminal"],["pair","base","terminal"],["rx"],
                                 ["pair","base","terminal","decoded"])):
            task.stage.setCurrentIndex(i)
            assert task.active == keys
            task.batch.setChecked(True)
            assert task.active == ["list"]
            task.batch.setChecked(False)
        task.stage.setCurrentIndex(0)
        task.pickers["pair"].set(inputs["pair"])
        for k,path in inputs.items():
            assert task.pickers[k].value()==path.resolve()
        task.start.click()
        end = time.monotonic()+40
        loop = C.QEventLoop()
        while task.worker is not None:
            if time.monotonic()>end:
                task.cancel()
                raise AssertionError("offline worker timeout")
            C.QTimer.singleShot(40,loop.quit)
            loop.exec()
        assert task.open.isEnabled(), task.log.toPlainText()
        task.open.click()
        app.processEvents()
        assert win.stack.currentIndex()==1
        view = win.results
        assert view.selector.count()==2 and view.grid.rowCount()==7
        assert view.numbers[0].text()=="7 / 7"
        view.grid.selectRow(3)
        assert "周期 3 " in view.cursor.text()
        view.flags[1].click()
        view.reset()
        view.selector.setCurrentIndex(1)
        assert view.numbers[0].text()=="1 / 2"
        assert view.grid.item(1,2).text()=="组不完整"
        assert view.doc["diagnostic_only"] and view.doc["provenance"]=="simulation"
        win.switch(0)
        task.independent.setChecked(True)
        assert task.active==["base","terminal","reference"]
        task.start.click()
        end = time.monotonic()+40
        while task.worker is not None:
            if time.monotonic()>end:
                task.cancel()
                raise AssertionError("independent worker timeout")
            C.QTimer.singleShot(40,loop.quit)
            loop.exec()
        assert task.open.isEnabled() and "独立配对" in task.log.toPlainText(),task.log.toPlainText()
        assert (task.latest/"mapping.json").is_file() and (task.latest/"C").exists()
        engine = binary/("toa-b1c-stream"+ext)
        if engine.is_file():
            from test_gnss import synthetic
            rx = synthetic(folder,binary/("toa-capture"+ext),"gnss-b1c")
            win.switch(2)
            gn = win.gnss
            gn.rx.set(rx)
            gn.prns.setText("3")
            gn.threshold.setValue(10000)
            gn.step.setCurrentIndex(gn.step.findData(500))
            gn.run.click()
            end = time.monotonic()+50
            while gn.worker:
                if time.monotonic()>end:
                    gn.cancel()
                    raise AssertionError("GNSS timeout")
                C.QTimer.singleShot(40,loop.quit)
                loop.exec()
            assert gn.view.isEnabled() and gn.latest,gn.log.toPlainText()
            gn.view.click()
            app.processEvents()
            assert win.stack.currentIndex()==3 and win.satellites.grid.rowCount()==0
            assert win.satellites.numbers[4].text()=="2"
            if len(sys.argv)>2:
                win.satellites.open(Path(sys.argv[2]))
                assert win.satellites.grid.rowCount()==188
                win.satellites.grid.selectRow(187)
                app.processEvents()
                assert win.satellites.sats.rowCount()==6 and "有效" in win.satellites.detail.text()
        def finish_job(work,view=True):
            work.run.click()
            deadline = time.monotonic()+60
            while work.worker is not None:
                if time.monotonic()>deadline:
                    work.cancel()
                    raise AssertionError("internal analysis timeout")
                C.QTimer.singleShot(40,loop.quit)
                loop.exec()
            assert work.view.isEnabled()==view and work.latest,work.log.toPlainText()

        if (binary/("toa-l1"+ext)).is_file() and engine.is_file():
            win.switch(2)
            gn.receiver.setCurrentIndex(gn.receiver.findData("l1"))
            gn.channels.setText("G01,E02")
            gn.l1threshold.setValue(80.)
            gn.doppler.setValue(1000.)
            gn.period.setValue(20)
            gn.phase.setValue(4)
            finish_job(gn)
            gn.view.click()
            app.processEvents()
            assert win.satellites.wide and win.satellites.grid.rowCount()==7
            assert win.satellites.numbers[2].text()=="0 / 7"
            previous = gn.latest
            gn.stage.setCurrentIndex(gn.stage.findData("derive"))
            gn.events.set(previous/"B")
            gn.systems.setCurrentIndex(gn.systems.findData("E"))
            finish_job(gn)
            assert gn.latest!=previous and (gn.latest/"C/report.json").is_file()
            if len(sys.argv)>3:
                win.satellites.open(sys.argv[3])
                assert win.satellites.grid.rowCount()==300
                win.satellites.grid.selectRow(230)
                app.processEvents()
                assert win.satellites.sats.rowCount()>=18 and "双系统" in win.satellites.detail.text()
        win.switch(4)
        cal = win.calibration
        cal.add()
        assert len(cal.rows)==1 and cal.series.currentData()=="srs.single"
        finish_job(cal)
        assert "7 / 7" in cal.state.text()
        from calibration_ui import Review,Summary,Library
        summary = Summary(cal.latest,win)
        summary.close()
        cal.mode.setCurrentIndex(cal.mode.findData("review"))
        finish_job(cal)
        review = Review(cal.latest,win)
        for i in range(review.mode.count()):
            review.mode.setCurrentIndex(i)
        assert review.records.rowCount()==2 and review.intervals.rowCount()>=2
        review.tabs.setCurrentIndex(2)
        assert not review.mode.isEnabled()
        html = folder/"在本机复核.html"
        review.export_to(html)
        review.close()
        deadline = time.monotonic()+40
        while review.exporting is not None:
            assert time.monotonic()<deadline, "report timeout"
            C.QTimer.singleShot(20,loop.quit)
            loop.exec()
        assert html.is_file() and html.name in review.description.text()
        review.close()
        cal.mode.setCurrentIndex(1)
        cal.installation.setText("unit test")
        cal.trial_table.item(0,4).setText("5.0")
        cal.trial_table.item(0,5).setText("simulation")
        finish_job(cal)
        model = cal.latest
        summary = Summary(model,win)
        summary.close()
        library = Library(model.parent,win)
        assert len(library.entries)==1
        library.pick()
        assert library.selected["state"]=="verified"
        library.close()
        cal.clear()
        cal.mode.setCurrentIndex(2)
        cal.model.set(model)
        alt = folder/"validation"
        alt.mkdir()
        _,vals = simulate(alt,binary/("toa-pair"+ext),binary/("toa-capture"+ext),"srs40")
        from analyze import Pipeline
        Pipeline(capture=binary/("toa-capture"+ext)).execute(vals,alt/"hold")
        cal.include(alt/"hold")
        finish_job(cal)
        assert "7 / 7" in cal.state.text()
        summary = Summary(cal.latest,win)
        summary.close()
        cal.mode.setCurrentIndex(cal.mode.findData("stations"))
        cal.terminal.set(vals["terminal"])
        cal.trim.setValue(100.)
        finish_job(cal)
        assert "0 个停留段" in cal.state.text()
        summary = Summary(cal.latest,win)
        summary.close()
        cal.mode.setCurrentIndex(cal.mode.findData("route_fit"))
        app.processEvents()
        geo = win.position
        win.switch(5)
        for mode in range(5):
            geo.mode.setCurrentIndex(mode)
            app.processEvents()
        geo.mode.setCurrentIndex(2)
        geo.arm.setChecked(True)
        geo.flu.setText("1.0，0.7，0.3")
        geo.obstruct.setChecked(True)
        finish_job(geo)
        geo.view.click()
        app.processEvents()
        chart = win.positions
        assert win.stack.currentIndex()==6 and chart.grid.rowCount()==6
        assert len(chart.data)==300 and chart.grid.item(0,1).text()=="200 / 300"
        for mode in range(4):
            chart.subset.setCurrentIndex(mode)
            app.processEvents()
        chart.flags["without_arm_ekf"].click()
        if len(sys.argv)>2:
            geo.mode.setCurrentIndex(0)
            geo.gnss.set(sys.argv[2])
            finish_job(geo)
            geo.view.click()
            app.processEvents()
            assert chart.grid.rowCount()==2 and "188 / 188"==chart.grid.item(0,1).text()
            assert chart.doc["truth"]=="none"
        if len(sys.argv)>3:
            geo.mode.setCurrentIndex(0)
            geo.gnss.set(sys.argv[3])
            geo.secondary.set(sys.argv[2])
            geo.dual.setChecked(True)
            finish_job(geo)
            geo.view.click()
            app.processEvents()
            assert chart.grid.item(0,1).text()=="188 / 300"
            assert chart.doc["counts"]["epochs_CGE"]==123
            for mode in range(4,7):
                chart.subset.setCurrentIndex(mode)
                app.processEvents()
                assert chart.series.listDataItems()
        import deliver
        win.switch(7)
        info,timing = deliver.plan(pair=list(inputs.values()),capture=binary/("toa-capture"+ext))
        exported = folder/"exported"
        digest = deliver.create(exported,info,timing)
        handoff = win.intake
        handoff.folder.set(exported)
        handoff.expected.setText(digest)
        finish_job(handoff)
        assert "外部摘要一致" in handoff.log.toPlainText()
        assert not handoff.satellite_view.isEnabled() and not handoff.transfer.isEnabled()
        handoff.view.click()
        app.processEvents()
        assert win.stack.currentIndex()==1 and (handoff.latest/"5g/C/report.json").is_file()
        assert not win.results.broadcast.isEnabled()
        from artifacts import save_new,sha256,read_json
        src = folder/"batch.json"
        save_new(src,[dict(handoff="exported",sha256=digest),dict(handoff="missing")])
        win.switch(7)
        handoff.many.setChecked(True)
        assert not handoff.expected.text()
        handoff.manifest.set(src)
        handoff.expected.setText(sha256(src))
        handoff.mode.setCurrentIndex(1)
        assert handoff.expected.text()==sha256(src)
        finish_job(handoff,False)
        result = read_json(handoff.latest/"summary.json")
        assert result["pinned"] and result["pinned_items"]==1 and result["failures"]==1
        handoff.many.setChecked(False)
        assert not handoff.expected.text()
        import importlib.util
        if importlib.util.find_spec("pycrate_asn1dir"):
            from test_sib1 import make
            rx = make(folder/"广播",binary/("toa-capture"+ext),2,0)
            package = folder/"导入广播"
            receipt = deliver.create(package,*deliver.plan(rx=rx,capture=binary/("toa-capture"+ext)))
            handoff.mode.setCurrentIndex(0)
            handoff.folder.set(package)
            handoff.expected.setText(receipt)
            handoff.rrc.setChecked(True)
            finish_job(handoff)
            assert handoff.view.text()=="查看广播"
            handoff.view.click()
            app.processEvents()
            assert win.stack.currentIndex()==8
            b = win.broadcast
            assert b.grid.rowCount()==1 and b.state.text()=="已解码",b.details.text()
            assert "98" in b.details.text() and "systemInformationBlockType1" in b.data.toPlainText()
        win.close()
        app.processEvents()
    print("Internal settings, worker, result receipt, charts, window table and selection passed")


if __name__=="__main__":
    main()
