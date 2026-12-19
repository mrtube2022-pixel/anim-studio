from __future__ import annotations

import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from backend.pipeline import premiere


class PremiereDetectionAndVideoTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        with premiere._BRIDGE_LOCK:
            premiere._PENDING_JOBS.clear()
            premiere._LAST_JOB = None
            premiere._LAST_HEARTBEAT = 0.0
            premiere._LAST_PROJECT = ""
            premiere._LAST_RESULT = None

    def tearDown(self):
        self._tmp.cleanup()

    def _make_dummy_exe(self, rel_dir: str, exe_name: str = "Adobe Premiere Pro.exe") -> Path:
        p = self.root / rel_dir / exe_name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"MZ_DUMMY")
        return p

    def test_version_tuple_normalization_and_beta_ordering(self):
        versions = [
            ("2024", "Adobe Premiere Pro 2024"),
            ("25.3", "Adobe Premiere Pro 2025"),
            ("2025", "Adobe Premiere Pro 2025"),
            ("2026 Beta", "Adobe Premiere Pro (Beta)"),
            ("2026", "Adobe Premiere Pro 2026"),
            ("26.1", "Adobe Premiere Pro 26.1"),
            ("14.0", "Adobe Premiere Pro 2020"),
            ("15.4", "Adobe Premiere Pro 2021"),
        ]
        ranked = sorted(
            versions,
            key=lambda item: premiere._parse_premiere_version_tuple(item[0], item[1]),
            reverse=True,
        )
        ordered_raw = [x[0] for x in ranked]
        self.assertEqual(
            ordered_raw,
            ["26.1", "2026", "2026 Beta", "25.3", "2025", "2024", "15.4", "14.0"],
        )
        self.assertEqual(
            premiere._parse_premiere_version_tuple("26.0", "Adobe Premiere Pro 2026"),
            premiere._parse_premiere_version_tuple("2026", "Adobe Premiere Pro 2026"),
        )
        self.assertEqual(
            premiere._parse_premiere_version_tuple("2026", "Adobe Premiere Pro (Beta)")[-1],
            0,
        )

    def test_windows_exe_version_graceful_fallback_on_dummy(self):
        dummy = self._make_dummy_exe("Dummy/Adobe Premiere Pro 2026")
        self.assertIsNone(premiere._get_windows_exe_version(dummy))
        with patch.object(premiere.os, "name", "posix"):
            self.assertIsNone(premiere._get_windows_exe_version(dummy))

    def test_multi_source_detection_dedup_and_sorting(self):
        drive_c = self.root / "C_ProgramFiles" / "Adobe"
        drive_d = self.root / "D_Custom" / "Adobe"
        exe_2024 = self._make_dummy_exe("C_ProgramFiles/Adobe/Adobe Premiere Pro 2024")
        exe_2025 = self._make_dummy_exe("C_ProgramFiles/Adobe/Adobe Premiere Pro 2025")
        exe_beta = self._make_dummy_exe("D_Custom/Adobe/Adobe Premiere Pro (Beta)/Adobe Premiere Pro 2026 Beta")
        exe_2026 = self._make_dummy_exe("D_Custom/Adobe/Adobe Premiere Pro 2026")
        exe_26_1 = self._make_dummy_exe("E_RegOnly/Adobe Premiere Pro 26.1")

        reg_entries = [
            {
                "exe": str(exe_2025),
                "version": "25.3",
                "name": "Adobe Premiere Pro 2025",
                "source": "registry",
            },
            {
                "exe": str(exe_26_1),
                "version": "26.1",
                "name": "Adobe Premiere Pro 26.1",
                "source": "registry",
            },
            {
                "exe": str(exe_beta),
                "version": "2026",
                "name": "Adobe Premiere Pro (Beta) 2026",
                "source": "registry",
            },
        ]

        path_exe = self._make_dummy_exe("PathOnly/Adobe Premiere Pro 2023")

        with patch.object(premiere, "_adobe_search_roots", return_value=[drive_c, drive_d]), \
             patch.object(premiere.shutil, "which", return_value=str(path_exe)):
            installs = premiere.detect_premiere_installations(registry_entries=reg_entries)

        # Deduplicated: exe_2025 and exe_beta appear in both registry and filesystem -> 6 unique exes total
        exes = [i["exe"] for i in installs]
        self.assertEqual(len(exes), 6)
        self.assertEqual(len({e.lower() for e in exes}), 6)

        # Newest first: 26.1 -> 2026 -> 2026 Beta -> 25.3 -> 2024 -> 2023
        self.assertEqual(Path(installs[0]["exe"]).resolve(), exe_26_1.resolve())
        self.assertEqual(Path(installs[1]["exe"]).resolve(), exe_2026.resolve())
        self.assertEqual(Path(installs[2]["exe"]).resolve(), exe_beta.resolve())
        self.assertEqual(Path(installs[3]["exe"]).resolve(), exe_2025.resolve())
        self.assertEqual(Path(installs[4]["exe"]).resolve(), exe_2024.resolve())
        self.assertEqual(Path(installs[5]["exe"]).resolve(), path_exe.resolve())

        for inst in installs:
            self.assertIn("version", inst)
            self.assertIn("file_version", inst)
            self.assertIn("name", inst)
            self.assertIn("exe", inst)
            self.assertIn("source", inst)

    def test_resolve_premiere_exe_matching_and_fallback(self):
        exe_2024 = self._make_dummy_exe("Adobe/Adobe Premiere Pro 2024")
        exe_25_3 = self._make_dummy_exe("Adobe/Adobe Premiere Pro 2025")
        exe_2026 = self._make_dummy_exe("Adobe/Adobe Premiere Pro 2026")
        custom_exe = self._make_dummy_exe("CustomPortable/Premiere_Custom")

        installs = [
            {
                "version": "2026",
                "file_version": "26.0.0.1",
                "name": "Adobe Premiere Pro 2026",
                "exe": str(exe_2026.resolve()),
                "source": "filesystem",
            },
            {
                "version": "25.3",
                "file_version": "25.3.0.10",
                "name": "Adobe Premiere Pro 2025",
                "exe": str(exe_25_3.resolve()),
                "source": "registry",
            },
            {
                "version": "2024",
                "file_version": "24.0.0.5",
                "name": "Adobe Premiere Pro 2024",
                "exe": str(exe_2024.resolve()),
                "source": "filesystem",
            },
        ]

        with patch.object(premiere, "detect_premiere_installations", return_value=installs):
            self.assertEqual(premiere.resolve_premiere_exe("auto")["exe"], str(exe_2026.resolve()))
            self.assertEqual(premiere.resolve_premiere_exe(str(exe_2024))["exe"], str(exe_2024.resolve()))
            self.assertEqual(premiere.resolve_premiere_exe("25.3")["exe"], str(exe_25_3.resolve()))
            # Normalized major match: "2025" matches "25.3"
            self.assertEqual(premiere.resolve_premiere_exe("2025")["exe"], str(exe_25_3.resolve()))
            # Uninstalled saved preference falls back to newest (installs[0])
            self.assertEqual(premiere.resolve_premiere_exe("2022")["exe"], str(exe_2026.resolve()))
            self.assertEqual(
                premiere.resolve_premiere_exe(str(self.root / "Missing/Adobe Premiere Pro.exe"))["exe"],
                str(exe_2026.resolve()),
            )
            # Custom existing exe path not in installs
            custom_res = premiere.resolve_premiere_exe(str(custom_exe))
            self.assertEqual(custom_res["exe"], str(custom_exe.resolve()))

        with patch.object(premiere, "detect_premiere_installations", return_value=[]):
            self.assertIsNone(premiere.resolve_premiere_exe("auto"))

    def test_resolve_premiere_exe_prefers_beta_when_explicitly_requested(self):
        exe_2026 = self._make_dummy_exe("Adobe/Adobe Premiere Pro 2026")
        exe_2026_beta = self._make_dummy_exe("Adobe/Adobe Premiere Pro (Beta)")
        installs = [
            {
                "version": "26.0",
                "file_version": "26.0.1.3",
                "name": "Adobe Premiere Pro 2026",
                "exe": str(exe_2026.resolve()),
                "source": "filesystem",
            },
            {
                "version": "26.0",
                "file_version": "26.0.0.50",
                "name": "Adobe Premiere Pro (Beta)",
                "exe": str(exe_2026_beta.resolve()),
                "source": "registry",
            },
        ]
        with patch.object(premiere, "detect_premiere_installations", return_value=installs):
            self.assertEqual(premiere.resolve_premiere_exe("26.0 Beta")["exe"], str(exe_2026_beta.resolve()))
            self.assertEqual(premiere.resolve_premiere_exe("2026 Beta")["exe"], str(exe_2026_beta.resolve()))
            self.assertEqual(premiere.resolve_premiere_exe("26.0")["exe"], str(exe_2026.resolve()))

    def test_is_premiere_running_and_launch_premiere(self):
        csv_out = '"System Idle Process","0","Services","0","8 K"\n"Adobe Premiere Pro (Beta).exe","1234","Console","1","500,000 K"\n'
        with patch.object(premiere.os, "name", "nt"), \
             patch("subprocess.check_output", return_value=csv_out):
            self.assertTrue(premiere.is_premiere_running())

        with patch.object(premiere.os, "name", "nt"), \
             patch("subprocess.check_output", return_value='"notepad.exe","456","Console","1","10,000 K"\n'):
            self.assertFalse(premiere.is_premiere_running())

        fake_exe = self._make_dummy_exe("Adobe/Adobe Premiere Pro 2026")
        xml_path = self.root / "ep_premiere.xml"
        xml_path.write_text("<xmeml/>", encoding="utf-8")

        with patch.object(premiere, "resolve_premiere_exe", return_value={
            "version": "2026",
            "file_version": "",
            "name": "Adobe Premiere Pro 2026",
            "exe": str(fake_exe),
            "source": "filesystem",
        }), \
             patch.object(premiere, "is_premiere_running", return_value=False), \
             patch.object(premiere, "is_bridge_connected", return_value=False), \
             patch.object(premiere, "reveal_xml_in_explorer", return_value={"ok": True}), \
             patch("subprocess.Popen") as mock_popen:
            res = premiere.launch_premiere(xml_path, preferred_version="auto", episode_name="Ep1")

        self.assertTrue(res["ok"])
        self.assertTrue(res["launched"])
        args, kwargs = mock_popen.call_args
        self.assertEqual(args[0], [str(fake_exe)])
        self.assertEqual(kwargs["cwd"], str(fake_exe.parent))
        self.assertTrue(kwargs["close_fds"])

    def test_heartbeat_preserves_last_project_on_empty_poll(self):
        premiere.record_bridge_heartbeat("DemoProject.prproj")
        self.assertEqual(premiere.bridge_status()["project_name"], "DemoProject.prproj")
        premiere.record_bridge_heartbeat("")
        premiere.record_bridge_heartbeat("   ")
        self.assertEqual(premiere.bridge_status()["project_name"], "DemoProject.prproj")

    def test_build_premiere_xml_video_modes_and_video_only_plans(self):
        ep_dir = self.root / "ep1"
        ep_dir.mkdir(parents=True, exist_ok=True)
        img1 = ep_dir / "p1_1.png"
        img2 = ep_dir / "p1_2.png"
        Image.new("RGB", (1920, 1080), (10, 20, 30)).save(img1)
        Image.new("RGB", (1920, 1080), (40, 50, 60)).save(img2)

        vid1 = ep_dir / "plan1_video.mp4"
        vid2 = ep_dir / "plan2_video.mp4"
        vid1.write_bytes(b"\x00\x00\x00\x18ftypisom")
        vid2.write_bytes(b"\x00\x00\x00\x18ftypisom")

        ep = {"id": 1, "name": "Test Ep", "folder": str(ep_dir)}
        plans = [
            {
                "id": 10,
                "number": 1,
                "start_sec": 0.0,
                "end_sec": 4.0,
                "images": [
                    {"id": 1, "idx": 1, "status": "done", "review": "approved", "path": str(img1)},
                    {"id": 2, "idx": 2, "status": "done", "review": "pending", "path": str(img2)},
                ],
            },
            {
                "id": 20,
                "number": 2,
                "start_sec": 4.0,
                "end_sec": 8.0,
                "images": [],  # Video-only plan with zero still images
            },
        ]
        video_clips = {
            10: {"id": 101, "plan_id": 10, "status": "done", "path": str(vid1)},
            20: {"id": 102, "plan_id": 20, "status": "done", "path": str(vid2)},
        }

        # 1. Default images_only ignores video-only plan 2 and ignores video_clips
        xml_img, sum_img = premiere.build_premiere_xml(ep, plans, fps=25, default_sec=4.0, video_clips=video_clips)
        self.assertEqual(sum_img["plans_included"], 1)
        self.assertEqual(sum_img["videos_included"], 0)
        root_img = ET.fromstring(xml_img.read_text(encoding="utf-8"))
        self.assertEqual(root_img.findtext(".//clipitem/stillframe"), "TRUE")

        # 2. replace_with_videos includes video-only plan 2 and never calls PIL on video paths
        real_dim = premiere._image_dimensions
        called_paths: list[Path] = []

        def _spy_dim(path: Path, default_w: int = 1920, default_h: int = 1080):
            called_paths.append(path)
            return real_dim(path, default_w, default_h)

        with patch.object(premiere, "_image_dimensions", side_effect=_spy_dim):
            xml_rep, sum_rep = premiere.build_premiere_xml(
                ep,
                plans,
                fps=25,
                default_sec=4.0,
                video_clips=video_clips,
                video_mode="replace_with_videos",
            )

        self.assertFalse(any(p.suffix == ".mp4" for p in called_paths))
        self.assertEqual(sum_rep["plans_included"], 2)
        self.assertEqual(sum_rep["videos_included"], 2)
        self.assertEqual(sum_rep["tracks"], 3)  # V1 videos + V2/V3 alternate stills for Plan 1
        root_rep = ET.fromstring(xml_rep.read_text(encoding="utf-8"))
        tracks_rep = root_rep.findall("./sequence/media/video/track")
        self.assertEqual(tracks_rep[0].findtext("enabled"), "TRUE")
        self.assertEqual(tracks_rep[1].findtext("enabled"), "FALSE")
        v1_clips = tracks_rep[0].findall("clipitem")
        self.assertEqual([c.findtext("name") for c in v1_clips], ["Plan_01_video", "Plan_02_video"])
        self.assertTrue(all(c.findtext("stillframe") == "FALSE" for c in v1_clips))

        # 3. video_overlay keeps still tracks V1..V2 and adds enabled V3 overlay track
        xml_ov, sum_ov = premiere.build_premiere_xml(
            ep,
            plans,
            fps=25,
            default_sec=4.0,
            video_clips=video_clips,
            video_mode="video_overlay",
        )
        self.assertEqual(sum_ov["tracks"], 3)
        self.assertEqual(sum_ov["videos_included"], 2)
        root_ov = ET.fromstring(xml_ov.read_text(encoding="utf-8"))
        tracks_ov = root_ov.findall("./sequence/media/video/track")
        self.assertEqual(tracks_ov[0].findtext("enabled"), "TRUE")
        self.assertEqual(tracks_ov[1].findtext("enabled"), "FALSE")
        self.assertEqual(tracks_ov[2].findtext("enabled"), "TRUE")
        ov_clips = tracks_ov[2].findall("clipitem")
        self.assertEqual([c.findtext("name") for c in ov_clips], ["Plan_01_video", "Plan_02_video"])
        self.assertEqual([(c.findtext("start"), c.findtext("end")) for c in ov_clips], [("0", "100"), ("100", "200")])

        # 4. Video-only episode (max_variants == 0) in both video modes emits >= 1 track
        video_only_plans = [plans[1]]
        for mode_name in ("replace_with_videos", "video_overlay"):
            xml_vo, sum_vo = premiere.build_premiere_xml(
                ep,
                video_only_plans,
                fps=25,
                default_sec=4.0,
                video_clips={20: video_clips[20]},
                video_mode=mode_name,
            )
            self.assertEqual(sum_vo["tracks"], 1)
            self.assertEqual(sum_vo["videos_included"], 1)
            root_vo = ET.fromstring(xml_vo.read_text(encoding="utf-8"))
            tracks_vo = root_vo.findall("./sequence/media/video/track")
            self.assertEqual(len(tracks_vo), 1)
            self.assertEqual(tracks_vo[0].findtext("enabled"), "TRUE")
            self.assertEqual(tracks_vo[0].findtext("./clipitem/stillframe"), "FALSE")

    def test_enqueue_premiere_clip_job(self):
        vid = self.root / "Plan_03" / "video_1.mp4"
        vid.parent.mkdir(parents=True, exist_ok=True)
        vid.write_bytes(b"mp4")

        job = premiere.enqueue_premiere_clip_job(
            vid,
            plan_number=3,
            action="add",
            episode_name="Ep3",
            start_sec=8.0,
            end_sec=12.5,
        )
        self.assertEqual(job["type"], "clip_action")
        self.assertEqual(job["action"], "add")
        self.assertEqual(job["plan_number"], 3)
        self.assertEqual(job["video_path"], str(vid.resolve()))
        self.assertEqual(job["start_sec"], 8.0)
        self.assertEqual(job["end_sec"], 12.5)

        popped = premiere.pop_pending_job("Demo.prproj")
        self.assertEqual(popped["id"], job["id"])
        self.assertIsNone(premiere.pop_pending_job(""))
        self.assertEqual(premiere.bridge_status()["project_name"], "Demo.prproj")

    def test_enqueue_premiere_job_dedup_and_project_episode_naming(self):
        xml_path = self.root / "ep1" / "timeline.xml"
        xml_path.parent.mkdir(parents=True, exist_ok=True)
        xml_path.write_text("<xmeml/>", encoding="utf-8")

        j1 = premiere.enqueue_premiere_job(xml_path, episode_name="قسمت ۱۱", project_name="تاریخ معاصر")
        j2 = premiere.enqueue_premiere_job(xml_path, episode_name="قسمت ۱۱", project_name="تاریخ معاصر")
        self.assertNotEqual(j1["id"], j2["id"])
        self.assertEqual(j2["prproj_path"], str(xml_path.resolve().parent / "تاریخ معاصر_قسمت ۱۱.prproj"))
        self.assertEqual(j2["project_name"], "تاریخ معاصر")
        self.assertEqual(j2["episode_name"], "قسمت ۱۱")

        with premiere._BRIDGE_LOCK:
            matching = [j for j in premiere._PENDING_JOBS if j.get("xml_path") == str(xml_path.resolve())]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["id"], j2["id"])

        # Fallback without project_name keeps xml stem .prproj
        j3 = premiere.enqueue_premiere_job(xml_path, episode_name="EpOnly")
        self.assertEqual(j3["prproj_path"], str(xml_path.resolve().with_suffix(".prproj")))

    def test_cep_background_service_and_auto_update(self):
        target = self.root / "cep_ext"
        with patch.object(premiere, "ensure_csxs_debug_mode", return_value=True):
            res = premiere.install_cep_extension(target_dir=target)
            self.assertTrue(res["ok"])
            self.assertTrue((target / "service.html").is_file())
            manifest = (target / "CSXS" / "manifest.xml").read_text(encoding="utf-8")
            self.assertIn("com.araagent.premiere.service", manifest)
            self.assertIn("com.adobe.csxs.events.ApplicationActivate", manifest)
            self.assertIn("com.adobe.csxs.events.ApplicationInitialized", manifest)
            self.assertIn('ExtensionBundleVersion="1.2.0"', manifest)
            svc_block = manifest.split('Id="com.araagent.premiere.service"', 1)[1]
            self.assertIn("<Geometry>", svc_block)
            self.assertIn("<Type>Custom</Type>", svc_block)
            host_jsx = (target / "jsx" / "host.jsx").read_text(encoding="utf-8")
            self.assertIn("app.openDocument(prprojPath)", host_jsx)
            self.assertIn("app.newProject(prprojPath)", host_jsx)
            self.assertIn("pf.parent.create()", host_jsx)
            self.assertIn("app.project.save()", host_jsx)

            # Up-to-date extension should not reinstall
            self.assertFalse(premiere.ensure_cep_up_to_date(target_dir=target))

            # Simulate outdated 1.1.0 extension missing service.html
            (target / "service.html").unlink()
            (target / "CSXS" / "manifest.xml").write_text(
                manifest.replace('ExtensionBundleVersion="1.2.0"', 'ExtensionBundleVersion="1.1.0"'),
                encoding="utf-8",
            )
            self.assertTrue(premiere.ensure_cep_up_to_date(target_dir=target))
            self.assertTrue((target / "service.html").is_file())
            self.assertIn('ExtensionBundleVersion="1.2.0"', (target / "CSXS" / "manifest.xml").read_text(encoding="utf-8"))

    def test_launch_premiere_focuses_running_and_skips_explorer_when_cep_installed(self):
        fake_exe = self._make_dummy_exe("Adobe/Adobe Premiere Pro 2026")
        fake_info = {
            "version": "2026",
            "file_version": "26.0.1.3",
            "name": "Adobe Premiere Pro 2026",
            "exe": str(fake_exe),
            "source": "registry",
        }
        xml_path = self.root / "ep_focus.xml"
        xml_path.write_text("<xmeml/>", encoding="utf-8")

        # 1) CEP installed + Premiere already running (not connected yet): focus window, no Popen, no Explorer
        with patch.object(premiere, "resolve_premiere_exe", return_value=fake_info), \
             patch.object(premiere, "is_bridge_connected", return_value=False), \
             patch.object(premiere, "is_cep_installed", return_value=True), \
             patch.object(premiere, "is_premiere_running", return_value=True), \
             patch.object(premiere, "ensure_cep_up_to_date", return_value=False), \
             patch.object(premiere, "focus_premiere_window", return_value=True) as mock_focus, \
             patch.object(premiere, "reveal_xml_in_explorer") as mock_reveal, \
             patch("subprocess.Popen") as mock_popen:
            res1 = premiere.launch_premiere(xml_path, episode_name="Ep1", project_name="Proj1")
            self.assertTrue(res1["ok"])
            self.assertFalse(res1["launched"])
            self.assertEqual(res1["mode"], "cep_queued")
            mock_focus.assert_called_once()
            mock_popen.assert_not_called()
            mock_reveal.assert_not_called()

        # 2) CEP installed + Premiere NOT running: launch Premiere exe, NO Explorer
        with patch.object(premiere, "resolve_premiere_exe", return_value=fake_info), \
             patch.object(premiere, "is_bridge_connected", return_value=False), \
             patch.object(premiere, "is_cep_installed", return_value=True), \
             patch.object(premiere, "is_premiere_running", return_value=False), \
             patch.object(premiere, "ensure_cep_up_to_date", return_value=False), \
             patch.object(premiere, "reveal_xml_in_explorer") as mock_reveal, \
             patch("subprocess.Popen") as mock_popen:
            res2 = premiere.launch_premiere(xml_path, episode_name="Ep1", project_name="Proj1")
            self.assertTrue(res2["ok"])
            self.assertTrue(res2["launched"])
            self.assertEqual(res2["mode"], "cep_queued")
            mock_popen.assert_called_once()
            mock_reveal.assert_not_called()

        # 3) CEP NOT installed + Premiere NOT running: launch Premiere exe AND open Explorer fallback
        with patch.object(premiere, "resolve_premiere_exe", return_value=fake_info), \
             patch.object(premiere, "is_bridge_connected", return_value=False), \
             patch.object(premiere, "is_cep_installed", return_value=False), \
             patch.object(premiere, "is_premiere_running", return_value=False), \
             patch.object(premiere, "ensure_cep_up_to_date", return_value=False), \
             patch.object(premiere, "reveal_xml_in_explorer") as mock_reveal, \
             patch("subprocess.Popen") as mock_popen:
            res3 = premiere.launch_premiere(xml_path, episode_name="Ep1", project_name="Proj1")
            self.assertTrue(res3["ok"])
            self.assertTrue(res3["launched"])
            self.assertEqual(res3["mode"], "explorer_fallback")
            mock_popen.assert_called_once()
            mock_reveal.assert_called_once()


if __name__ == "__main__":
    unittest.main()
