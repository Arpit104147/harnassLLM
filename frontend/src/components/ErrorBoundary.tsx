import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertTriangle } from "lucide-react";
import { noteProblem, problemForm } from "../utils/problems";

interface Props {
  /** The part of the app this guards, such as "The conversation" */
  title: string;
  /** Opens the page for reporting a problem. Without it there is only the form on GitHub */
  onReport?: () => void;
  children: ReactNode;
}

interface State {
  error: Error | null;
}

/** Keeps a mistake in one part of the window from taking down the rest. */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(`[${this.props.title}]`, error, info);
    noteProblem(this.props.title, error);
  }

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="stream-error-card boundary" role="alert">
        <AlertTriangle size={15} className="stream-error-icon" />
        <div className="stream-error-text">
          <strong>{this.props.title} could not be shown.</strong>
          <br />
          {error.message}
        </div>
        {this.props.onReport ? (
          <button type="button" className="btn" onClick={this.props.onReport}>
            Report it
          </button>
        ) : (
          <a className="btn" href={problemForm()} target="_blank" rel="noreferrer">
            Report it
          </a>
        )}
        <button type="button" className="btn" onClick={() => this.setState({ error: null })}>
          Try again
        </button>
      </div>
    );
  }
}
