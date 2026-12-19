function araPing() {
    try {
        var name = "";
        if (app && app.project && app.project.name) {
            name = app.project.name;
        }
        return "OK|" + name;
    } catch (e) {
        return "OK|";
    }
}

function araImportXml(xmlPath, prprojPath, seqName) {
    try {
        var xmlFile = new File(xmlPath);
        if (!xmlFile || !xmlFile.exists) {
            return "ERR|فایل XML پیدا نشد: " + xmlPath;
        }

        var needProject = false;
        if (!app.project || !app.project.rootItem) {
            needProject = true;
        } else {
            try {
                var curPath = _araNormPath(app.project.path || "");
                var targetPath = _araNormPath(prprojPath || "");
                var isEmpty = app.project.rootItem.children.numItems === 0;
                if (!curPath && isEmpty) {
                    needProject = true;
                } else if (targetPath && curPath !== targetPath && isEmpty) {
                    needProject = true;
                }
            } catch (errCheck) {
                needProject = true;
            }
        }

        if (needProject && prprojPath) {
            var pf = new File(prprojPath);
            if (pf.parent && !pf.parent.exists) {
                try { pf.parent.create(); } catch (eMk) {}
            }
            if (pf.exists) {
                var opened = app.openDocument(prprojPath);
                if (!opened && (!app.project || !app.project.rootItem)) {
                    return "ERR|خطا در باز کردن پروژه موجود: " + prprojPath;
                }
            } else {
                var created = app.newProject(prprojPath);
                if (!created && (!app.project || !app.project.rootItem)) {
                    return "ERR|خطا در ساخت پروژه جدید: " + prprojPath;
                }
            }
        }

        if (!app.project || !app.project.rootItem) {
            return "ERR|امکان باز کردن یا ساخت پروژه پریمیر وجود نداشت.";
        }

        var beforeIds = {};
        if (app.project && app.project.sequences) {
            var i;
            for (i = 0; i < app.project.sequences.numSequences; i++) {
                var s0 = app.project.sequences[i];
                if (s0 && s0.sequenceID) {
                    beforeIds[s0.sequenceID] = true;
                }
            }
        }

        var imported = app.project.importFiles([xmlPath], true, app.project.rootItem, false);
        var targetSeq = null;
        if (app.project && app.project.sequences && app.project.sequences.numSequences > 0) {
            var j;
            for (j = app.project.sequences.numSequences - 1; j >= 0; j--) {
                var s1 = app.project.sequences[j];
                if (s1 && s1.sequenceID && !beforeIds[s1.sequenceID]) {
                    targetSeq = s1;
                    break;
                }
            }
            if (!targetSeq) {
                targetSeq = app.project.sequences[app.project.sequences.numSequences - 1];
            }
        }

        if (targetSeq && targetSeq.sequenceID) {
            app.project.openSequence(targetSeq.sequenceID);
            try { app.project.save(); } catch (eSave) {}
            return "OK|" + (targetSeq.name || seqName || "Sequence");
        }

        if (!imported) {
            return "ERR|Import returned false for XML";
        }
        try { app.project.save(); } catch (eSave2) {}
        return "OK|" + (seqName || "imported");
    } catch (e) {
        return "ERR|" + String(e);
    }
}

function _araFindOrCreateBin(parentItem, binName) {
    try {
        var i;
        for (i = 0; i < parentItem.children.numItems; i++) {
            var ch = parentItem.children[i];
            if (ch && ch.name === binName && (ch.type === 2 || (typeof ProjectItemType !== "undefined" && ch.type === ProjectItemType.BIN))) {
                return ch;
            }
        }
        return parentItem.createBin(binName);
    } catch (e) {
        return parentItem;
    }
}

function _araNormPath(p) {
    return String(p || "").replace(/\\/g, "/").toLowerCase();
}

function _araBaseName(p) {
    var s = String(p || "").replace(/\\/g, "/");
    var idx = s.lastIndexOf("/");
    return idx >= 0 ? s.slice(idx + 1).toLowerCase() : s.toLowerCase();
}

function _araFindClipItemInBin(binItem, videoPath) {
    if (!binItem || !binItem.children) return null;
    var targetNorm = _araNormPath(videoPath);
    var targetBase = _araBaseName(videoPath);
    var fallback = null;
    var i;
    for (i = binItem.children.numItems - 1; i >= 0; i--) {
        var ch = binItem.children[i];
        if (!ch) continue;
        try {
            if (typeof ch.getMediaPath === "function") {
                var mp = _araNormPath(ch.getMediaPath());
                if (mp && mp === targetNorm) {
                    return ch;
                }
            }
        } catch (errMp) {}
        if (!fallback && _araBaseName(ch.name) === targetBase) {
            fallback = ch;
        }
    }
    return fallback;
}

function araApplyVideoClip(videoPath, planNumber, action, startSec, endSec) {
    try {
        if (!app.project || !app.project.rootItem) {
            return "ERR|هیچ پروژه فعالی در پریمیر باز نیست.";
        }
        var seq = app.project.activeSequence;
        if (!seq) {
            return "ERR|هیچ سکانس فعالی در پریمیر باز نیست.";
        }

        var targetBin = _araFindOrCreateBin(app.project.rootItem, "Stage 5 Videos");
        var importedItem = _araFindClipItemInBin(targetBin, videoPath);
        if (!importedItem) {
            var okImport = app.project.importFiles([videoPath], true, targetBin, false);
            importedItem = _araFindClipItemInBin(targetBin, videoPath);
            if (!importedItem && targetBin !== app.project.rootItem) {
                importedItem = _araFindClipItemInBin(app.project.rootItem, videoPath);
            }
            if (!importedItem || !okImport) {
                if (!importedItem) {
                    return "ERR|امکان ایمپورت فایل ویدیو به پروژه پریمیر وجود نداشت.";
                }
            }
        }

        var num = parseInt(planNumber, 10);
        if (isNaN(num)) num = 0;
        var padNum = (num < 10 ? "0" : "") + String(num);
        var planPrefix = "Plan_" + padNum;

        var vTrack0 = seq.videoTracks && seq.videoTracks.numTracks > 0 ? seq.videoTracks[0] : null;
        var matchedClip = null;
        if (vTrack0 && vTrack0.clips) {
            var k;
            for (k = 0; k < vTrack0.clips.numItems; k++) {
                var c = vTrack0.clips[k];
                if (c && c.name) {
                    var cname = String(c.name);
                    if (cname === planPrefix || cname.indexOf(planPrefix + "_") === 0) {
                        matchedClip = c;
                        break;
                    }
                }
            }
        }

        var insertTime = null;
        if (matchedClip && matchedClip.start) {
            insertTime = matchedClip.start;
        } else if (startSec !== null && startSec !== undefined && !isNaN(Number(startSec))) {
            insertTime = new Time();
            insertTime.seconds = Number(startSec);
        } else if (vTrack0 && vTrack0.clips && vTrack0.clips.numItems > 0) {
            insertTime = vTrack0.clips[vTrack0.clips.numItems - 1].end;
        } else {
            insertTime = new Time();
            insertTime.seconds = 0;
        }

        var act = String(action || "replace").toLowerCase();
        if (act === "add") {
            if (!seq.videoTracks || seq.videoTracks.numTracks < 2) {
                try {
                    app.enableQE();
                    if (typeof qe !== "undefined" && qe.project && typeof qe.project.getActiveSequence === "function") {
                        var qeSeq = qe.project.getActiveSequence();
                        if (qeSeq && typeof qeSeq.addTracks === "function") {
                            qeSeq.addTracks(1, seq.videoTracks ? seq.videoTracks.numTracks : 1, 0);
                        }
                    }
                } catch (qeErr) {}
            }
            if (!seq.videoTracks || seq.videoTracks.numTracks < 2) {
                return "ERR|برای افزودن روی ترک جداگانه، ابتدا یک ترک ویدیوی V2 در پریمیر اضافه کنید.";
            }
            seq.videoTracks[1].overwriteClip(importedItem, insertTime);
            return "OK|" + planPrefix + " روی ترک V2 اضافه شد.";
        }

        if (!vTrack0) {
            return "ERR|سکانس فعال هیچ ترک ویدیویی (V1) ندارد.";
        }
        vTrack0.overwriteClip(importedItem, insertTime);
        return "OK|" + planPrefix + " روی ترک V1 جایگزین شد.";
    } catch (e) {
        return "ERR|" + String(e);
    }
}
