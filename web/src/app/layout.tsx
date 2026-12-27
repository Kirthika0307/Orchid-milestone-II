import type { Metadata } from "next";
import { CompareProvider } from "@/context/CompareContext";
import { DisclaimerBanner } from "@/components/DisclaimerBanner";
import { SiteFooter } from "@/components/SiteFooter";
import { SiteHeader } from "@/components/SiteHeader";
import "./globals.css";

export const metadata: Metadata = {
  title: {
    default: "OMII — CDSCO Oncology Approval Records",
    template: "%s | OMII",
  },
  description:
    "Explore CDSCO approval records for cancer medicines and preventive vaccines in India.",
  icons: { icon: "/logo.jpg", apple: "/logo.jpg" },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en">
      <body>
        <CompareProvider>
          <SiteHeader />
          <DisclaimerBanner />
          {children}
          <SiteFooter />
        </CompareProvider>
      </body>
    </html>
  );
}
