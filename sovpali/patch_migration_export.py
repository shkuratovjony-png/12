from pathlib import Path
p=Path("app.py")
s=p.read_text(encoding="utf-8")
anchor="if __name__=='__main__':"
i=s.rfind(anchor)
if i<0: raise SystemExit("Missing main guard")
injection="from migration_source import mount_transfer as _mount_sovpali_transfer\n_mount_sovpali_transfer(app, False)\n\n"
if "_mount_sovpali_transfer" in s: raise SystemExit("Already patched")
p.write_text(s[:i]+injection+s[i:],encoding="utf-8")
