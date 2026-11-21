import "./style.css";

export const metadata = { title: "Kite — Personal Search", description: "Private hybrid knowledge search" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return <html lang="en"><body>{children}</body></html>;
}
