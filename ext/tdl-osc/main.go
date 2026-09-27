// tdl-osc: the two things tdl can't do for osc. Run by tdl as `tdl osc delete <chat id> <message id>...` or
// `tdl osc edit <chat id> <message id> <caption>`, so it uses the existing tdl login: no bot, no extra setup.
package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strconv"

	"github.com/gotd/td/telegram/query"
	"github.com/gotd/td/tg"
	"github.com/iyear/tdl/extension"
)

func main() {
	extension.New(extension.Options{})(func(ctx context.Context, e *extension.Extension) error {
		args := os.Args[1:]
		if len(args) < 3 || (args[0] != "delete" && !(args[0] == "edit" && len(args) == 4)) {
			return errors.New("usage: tdl osc delete <chat id> <message id>... | tdl osc edit <chat id> <message id> <caption>")
		}
		chat, err := strconv.ParseInt(args[1], 10, 64)
		if err != nil {
			return fmt.Errorf("chat id: %w", err)
		}
		if args[0] == "edit" {
			return edit(ctx, e.Client().API(), chat, args[2], args[3])
		}
		ids := make([]int, 0, len(args)-2)
		for _, a := range args[2:] {
			id, err := strconv.Atoi(a)
			if err != nil || id <= 0 {
				return fmt.Errorf("message id %q: not a positive number", a)
			}
			ids = append(ids, id)
		}
		api := e.Client().API()
		ch, err := findChannel(ctx, api, chat)
		if err != nil {
			return err
		}
		for start := 0; start < len(ids); start += 100 { // Telegram takes at most 100 per call
			end := min(start+100, len(ids))
			if _, err := api.ChannelsDeleteMessages(ctx, &tg.ChannelsDeleteMessagesRequest{Channel: ch, ID: ids[start:end]}); err != nil {
				return fmt.Errorf("delete: %w", err)
			}
		}
		fmt.Printf("deleted %d\n", len(ids))
		return nil
	})
}

// edit replaces one message's caption (the file stays; osc keeps folders and categories in captions).
func edit(ctx context.Context, api *tg.Client, chat int64, msg, caption string) error {
	id, err := strconv.Atoi(msg)
	if err != nil || id <= 0 {
		return fmt.Errorf("message id %q: not a positive number", msg)
	}
	ch, err := findChannel(ctx, api, chat)
	if err != nil {
		return err
	}
	_, err = api.MessagesEditMessage(ctx, &tg.MessagesEditMessageRequest{
		Peer: &tg.InputPeerChannel{ChannelID: ch.ChannelID, AccessHash: ch.AccessHash}, ID: id, Message: caption})
	if err != nil && !tg.IsMessageNotModified(err) { // same caption again: nothing to do
		return fmt.Errorf("edit: %w", err)
	}
	fmt.Println("edited 1")
	return nil
}

// findChannel returns the group as an InputChannel; its access hash comes from the dialog list.
func findChannel(ctx context.Context, api *tg.Client, id int64) (*tg.InputChannel, error) {
	iter := query.GetDialogs(api).BatchSize(100).Iter()
	for iter.Next(ctx) {
		if c, ok := iter.Value().Entities.Channels()[id]; ok {
			return c.AsInput(), nil
		}
	}
	if err := iter.Err(); err != nil {
		return nil, fmt.Errorf("list chats: %w", err)
	}
	return nil, fmt.Errorf("group %d not found in your chats", id)
}
