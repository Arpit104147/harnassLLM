export function Timeline({ events }: { events: { when: string; what: string }[] }) {
  return (
    <div role="img" aria-label={`Timeline. ${events.map((e) => `${e.when}: ${e.what}`).join(". ")}`}>
      <ol className="picture-timeline">
        {events.map((event, i) => (
          <li key={i}>
            <b>{event.when}</b>
            <span>{event.what}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}
