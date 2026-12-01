import { createToastApi, setOnWsMessageToast } from './modules/toast_manager.js';
import { createSseApi, initSSEClient, registrarMensajeWS } from './modules/sse_client.js';

setOnWsMessageToast(registrarMensajeWS);

window.JobDevsToast = createToastApi();
window.JobDevsSSE = createSseApi();

initSSEClient();
