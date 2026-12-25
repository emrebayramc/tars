/** Preserve both initial diagnostics and terminal evidence while the full stream is logged. */
export class BoundedShellOutput {
	private head = "";
	private tail = "";
	private total = 0;
	truncated = false;

	constructor(private readonly maxChars: number) {}

	append(text: string): void {
		this.total += text.length;
		const tailChars = Math.floor(this.maxChars / 4);
		if (!this.truncated) {
			this.head += text;
			if (this.head.length > this.maxChars) {
				this.tail = this.head.slice(-tailChars);
				this.head = this.head.slice(0, this.maxChars - tailChars);
				this.truncated = true;
			}
		} else {
			this.tail = (this.tail + text).slice(-tailChars);
		}
	}

	get text(): string {
		if (!this.truncated) { return this.head; }
		const omitted = this.total - this.head.length - this.tail.length;
		return `${this.head}\n[... ${omitted} characters omitted from executor capture ...]\n${this.tail}`;
	}
}
