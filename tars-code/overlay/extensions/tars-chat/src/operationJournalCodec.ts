/* Lossless terminal-payload compression; operation identity and replay fences stay visible. */
import { gzipSync, gunzipSync } from "zlib";
import type { OperationJournalRecord } from "./operationJournal";

export function encodeJournalRecord(record: OperationJournalRecord): string {
	if (typeof record.result !== "string") return JSON.stringify(record);
	const { result, inlineOutput, ...metadata } = record;
	const payload = JSON.stringify({ result, ...(inlineOutput !== undefined ? { inlineOutput } : {}) });
	const compressedPayload = gzipSync(Buffer.from(payload, "utf8")).toString("base64");
	const encoded = JSON.stringify({ ...metadata, compressedPayload, payloadEncoding: "gzip-json-base64" });
	const plain = JSON.stringify(record);
	return encoded.length < plain.length ? encoded : plain;
}

export function decodeJournalRecord(line: string): OperationJournalRecord {
	const record = JSON.parse(line) as OperationJournalRecord;
	if (record.payloadEncoding === "gzip-json-base64") {
		if (typeof record.compressedPayload !== "string" || record.result !== undefined || record.inlineOutput !== undefined) {
			throw new Error("Invalid compressed operation result");
		}
		const payload = JSON.parse(gunzipSync(Buffer.from(record.compressedPayload, "base64")).toString("utf8"));
		if (!payload || typeof payload.result !== "string"
			|| payload.inlineOutput !== undefined && typeof payload.inlineOutput !== "string"
			|| Object.keys(payload).some(key => key !== "result" && key !== "inlineOutput")) {
			throw new Error("Invalid operation payload");
		}
		Object.assign(record, payload);
		delete record.compressedPayload;
		delete record.payloadEncoding;
	} else if (record.payloadEncoding !== undefined) {
		throw new Error("Unsupported operation payload encoding; do not replay");
	}
	return record;
}
