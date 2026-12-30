//? Rasa Chatbot Types
export interface RasaRequestOptions {
  timeout?: number;
}

export interface RasaMessage {
  text?: string;
  type?: string;
  image?: string;
  url?: string;
  buttons?: RasaButton[];
  [key: string]: unknown;
}

export interface RasaButton {
  title?: string;
  payload?: string;
  url?: string;
  type?: string;
  [key: string]: unknown;
}

export interface RasaResponse {
  messages: RasaMessage[];
  error?: string;
  [key: string]: unknown;
}

interface AvailabilityResponse {
  status?: string;
}

interface HttpError extends Error {
  status?: number;
}

//? Database Types

export interface Conversation {
  id: number;
  username: string;
  title: string;
  /** Unique ID used as the Rasa sender, so each conversation has its own tracker. */
  senderId: string;
  createdAt: string;
  updatedAt: string;
}

export interface ChatButton {
  title?: string;
  payload?: string;
  url?: string;
  type?: string;
  [key: string]: unknown;
}

export interface ChatMessage {
  id: number;
  conversationId: number;
  sender: 'user' | 'bot';
  message: string;
  timestamp: string;
  image: string | null;
  buttons: ChatButton[];
  /** 'intro' marks Milo's opening message, which is shown apart from the chat. */
  kind?: 'intro';
}

type NewConversation = Omit<Conversation, 'id'>;

type NewMessage = Omit<ChatMessage, 'id'>;

//? App-wide Types / Other types and such..
export type Profile = {
  username: string;
  avatar: string | null;
};