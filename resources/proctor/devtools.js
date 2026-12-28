'use strict';

// Runs as a worker. Open developer tools pause it at the debugger statement, so it stops answering.
onmessage = event => {
    debugger; // eslint-disable-line no-debugger
    postMessage(event.data);
};
postMessage('ready');
