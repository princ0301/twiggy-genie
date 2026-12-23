import "./globals.css";

export const metadata = { title: "Twiggy Genie", description: "Your safety-first food concierge" };

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}
