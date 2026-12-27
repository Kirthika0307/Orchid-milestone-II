import Link from "next/link";

export function SiteFooter() {
  return (
    <footer className="site-footer">
      <div className="footer-inner">
        <div>
          <Link className="footer-brand" href="/">
            OMII
          </Link>
          <p>CDSCO approval information, with traceable sources.</p>
          <p><Link href="/admin">Admin operations</Link></p>
        </div>
        <p className="footer-disclaimer">
          For information only; consult a qualified oncologist. Not a medical advisor. Not
          affiliated with CDSCO.
        </p>
      </div>
    </footer>
  );
}
