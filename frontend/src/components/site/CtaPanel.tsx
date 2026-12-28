import ChatCtas from "./ChatCtas";

interface Props {
  heading: string;
  /** Body text; may contain links. */
  children: React.ReactNode;
}

/** The dark call-to-action panel that closes most pages. */
export default function CtaPanel({ heading, children }: Props) {
  return (
    <section className="pub-section pub-section--tight">
      <div className="pub-wrap">
        <div className="pub-panel pub-cta">
          <h2 className="pub-heading pub-heading--on-ink">{heading}</h2>
          <p className="pub-body pub-body--on-ink">{children}</p>
          <div className="pub-actions pub-actions--center">
            <ChatCtas onInk />
          </div>
        </div>
      </div>
    </section>
  );
}
