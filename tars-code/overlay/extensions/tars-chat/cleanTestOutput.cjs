const fs = require('node:fs');

if (fs.existsSync('out')) {
	for (const name of fs.readdirSync('out')) {
		if (name.endsWith('.test.js')) fs.rmSync(`out/${name}`);
	}
}
