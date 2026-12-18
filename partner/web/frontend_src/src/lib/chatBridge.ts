import { createContext, useContext } from "react";
import type { ConversationSummary } from "./api";

// Shell <-> Chat bridge: the fixed sidebar lives in the shell while Chat keeps
// owning all conversation state (loading, sending, streaming, scroll).  Chat
// publishes a snapshot + actions; the shell renders the sidebar and calls back.
export interface ChatListSnapshot {
  conversations: ConversationSummary[];
  total: number;
  hasMore: boolean;
  loadingMore: boolean;
  loading?: boolean;
  error: string;
  activeId: string;
}

export interface ChatListActions {
  newChat: () => void;
  open: (conversationId: string) => void;
  rename: (item: ConversationSummary) => void;
  loadMore: () => void;
  retry: () => void;
}

export interface ShellBridge {
  register: (snapshot: ChatListSnapshot, actions: ChatListActions) => void;
}

export const EMPTY_CHAT_SNAPSHOT: ChatListSnapshot = {
  conversations: [],
  total: 0,
  hasMore: false,
  loadingMore: false,
  loading: true,
  error: "",
  activeId: "",
};

export const ShellBridgeContext = createContext<ShellBridge | null>(null);

export function useShellBridge(): ShellBridge | null {
  return useContext(ShellBridgeContext);
}
