# PyInstaller: "pyinstaller aes67ctrl.spec" packs the program with Python, PyQt6 and numpy
# for the system it runs on: dist/aes67ctrl (one file), on macOS dist/aes67ctrl.app.
import sys

a = Analysis(["aes67ctrl.py"])
pyz = PYZ(a.pure)

if sys.platform == "darwin":
    exe = EXE(pyz, a.scripts, exclude_binaries=True, name="aes67ctrl", console=False)
    BUNDLE(COLLECT(exe, a.binaries, a.datas, name="aes67ctrl"), name="aes67ctrl.app",
           bundle_identifier="org.openmixerproject.aes67ctrl",
           info_plist={
               "NSHighResolutionCapable": True,
               "LSMinimumSystemVersion": "13.0",       # what the packages are taken for in the workflow
               "NSLocalNetworkUsageDescription": "aes67ctrl finds and controls the audio devices on the local "
                                                 "network and listens to their AES67 streams.",
           })
else:
    EXE(pyz, a.scripts, a.binaries, a.datas, name="aes67ctrl")
